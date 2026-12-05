"""LiveKit Agents entrypoint connecting prewarmed VAD, WebRTC audio, MCPToolset, and stage waterfall telemetry."""

from __future__ import annotations

import asyncio
import json
import os
import time
import weakref
from typing import Any

import certifi

# Point OpenSSL/httpx/aiohttp at certifi CA bundle instead of blocking on Windows Registry cert scans
# (skip only when an explicit HTTPS_PROXY uses an enterprise/local MITM CA from the OS trust store).
if not (os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY")):
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())

import httpx
from dotenv import load_dotenv
from livekit import rtc
from livekit.agents import AgentServer, AgentSession, JobContext, JobProcess, cli, metrics
from livekit.agents.llm.mcp import MCPServerHTTP, MCPToolOptions, MCPToolset
from livekit.agents.llm.tool_context import ToolFlag
from livekit.agents.metrics.usage import LLMModelUsage, STTModelUsage, TTSModelUsage
from livekit.agents.voice import room_io
from livekit.agents.voice.transcription import synchronizer as sync_mod

from agent.concierge import (
    IDLE_NUDGE_FIRST_SECONDS,
    IDLE_NUDGE_SECOND_SECONDS,
    ClinicConcierge,
    multilingual_hyphenate_word,
    prune_chat_context,
)
from agent.fallbacks import ProviderCircuitBreaker
from agent.providers import (
    apply_tts_language_routing,
    build_llm_chain,
    build_resilient_stt,
    build_resilient_tts,
    build_vad_and_turn_handling,
    load_fast_vad,
    resolve_effective_providers,
    warm_tts_pool,
)
from backend.nlu import detect_language


def install_multilingual_transcript_hyphenator() -> None:
    """Install Devanagari + English syllable estimator into LiveKit's TranscriptSynchronizer."""
    kw = getattr(sync_mod.TranscriptSynchronizer.__init__, "__kwdefaults__", None)
    if isinstance(kw, dict) and "hyphenate_word" in kw:
        kw["hyphenate_word"] = multilingual_hyphenate_word


install_multilingual_transcript_hyphenator()

load_dotenv()

# Ensure local FastAPI/MCP traffic never gets intercepted by corporate/system HTTP proxies.
for _no_proxy_var in ("NO_PROXY", "no_proxy"):
    _existing = os.environ.get(_no_proxy_var, "")
    _parts = [p.strip() for p in _existing.split(",") if p.strip()]
    for _local in ("127.0.0.1", "localhost"):
        if _local not in _parts:
            _parts.append(_local)
    os.environ[_no_proxy_var] = ",".join(_parts)

ALLOWED_MCP_TOOLS = [
    "search_business_facts",
    "list_doctors",
    "check_patient_by_phone",
    "verify_caller",
    "register_patient",
    "list_available_slots",
    "list_my_appointments",
    "book_appointment",
    "reschedule_appointment",
    "cancel_appointment",
    "get_operation_status",
    "create_handoff_ticket",
]

# Approximate per-unit variable prices (USD) for live Cost per Resolved Call observability.
# Combines STT + LLM (cached prefix aware) + TTS + LiveKit WebRTC media transport.
RATE_CARD = {
    "deepgram_stt_per_min": 0.0077,
    "deepgram_tts_per_1k_chars": 0.030,
    "sarvam_stt_per_min": 0.0058,       # ~Rs 0.49 / min
    "sarvam_tts_per_1k_chars": 0.0238,  # ~Rs 2.00 / 1k chars
    "gemini_in_per_1m": 0.075,
    "gemini_cached_per_1m": 0.01875,
    "gemini_out_per_1m": 0.30,
    "sarvam_llm_in_per_1m": 0.20,
    "sarvam_llm_out_per_1m": 0.60,
    "livekit_webrtc_per_participant_min": 0.0005,  # 2 participants (caller + agent) = $0.001/call-min post free 5k mins
}

server = AgentServer()


def prewarm(proc: JobProcess) -> None:
    """Preload Silero VAD, hyphenation regexes, and GenAI LLM client once per worker process."""
    proc.userdata["vad"] = load_fast_vad()
    try:
        multilingual_hyphenate_word("appointment")
        multilingual_hyphenate_word("अपॉइंटमेंट")
    except Exception:
        pass
    try:
        breaker = ProviderCircuitBreaker(cooldown_seconds=60.0)
        _, eff_llm = resolve_effective_providers()
        proc.userdata["llm_chain"] = build_llm_chain(breaker, llm_provider=eff_llm)
        proc.userdata["llm_chain_provider"] = eff_llm
        proc.userdata["llm_chain_loop"] = None
    except Exception:
        pass


server.setup_fnc = prewarm


def _estimate_cost_breakdown(
    speech_provider: str,
    llm_provider: str,
    stt_seconds: float,
    tts_chars: int,
    in_tok: int,
    cached_tok: int,
    out_tok: int,
    call_duration_seconds: float | None = None,
) -> dict[str, float]:
    """Return itemized USD cost breakdown across STT, LLM, TTS, and LiveKit WebRTC transport."""
    stt_rate = RATE_CARD["sarvam_stt_per_min"] if speech_provider == "sarvam" else RATE_CARD["deepgram_stt_per_min"]
    tts_rate = RATE_CARD["sarvam_tts_per_1k_chars"] if speech_provider == "sarvam" else RATE_CARD["deepgram_tts_per_1k_chars"]
    stt_cost = (stt_seconds / 60.0) * stt_rate
    tts_cost = (tts_chars / 1000.0) * tts_rate

    if llm_provider == "sarvam":
        llm_cost = (in_tok / 1_000_000) * RATE_CARD["sarvam_llm_in_per_1m"] + (
            out_tok / 1_000_000
        ) * RATE_CARD["sarvam_llm_out_per_1m"]
    else:
        billable_in = max(0, in_tok - cached_tok)
        llm_cost = (
            (billable_in / 1_000_000) * RATE_CARD["gemini_in_per_1m"]
            + (cached_tok / 1_000_000) * RATE_CARD["gemini_cached_per_1m"]
            + (out_tok / 1_000_000) * RATE_CARD["gemini_out_per_1m"]
        )

    transport_seconds = max(float(call_duration_seconds or 0.0), float(stt_seconds or 0.0))
    # Two participants (caller + agent worker) share the WebRTC room during an active call.
    livekit_cost = (transport_seconds / 60.0) * 2.0 * RATE_CARD["livekit_webrtc_per_participant_min"]
    total = stt_cost + tts_cost + llm_cost + livekit_cost
    return {
        "stt_cost_usd": round(stt_cost, 6),
        "tts_cost_usd": round(tts_cost, 6),
        "llm_cost_usd": round(llm_cost, 6),
        "livekit_cost_usd": round(livekit_cost, 6),
        "total_cost_usd": round(total, 6),
    }


def _estimate_cost_usd(
    speech_provider: str,
    llm_provider: str,
    stt_seconds: float,
    tts_chars: int,
    in_tok: int,
    cached_tok: int,
    out_tok: int,
    call_duration_seconds: float | None = None,
) -> float:
    return _estimate_cost_breakdown(
        speech_provider=speech_provider,
        llm_provider=llm_provider,
        stt_seconds=stt_seconds,
        tts_chars=tts_chars,
        in_tok=in_tok,
        cached_tok=cached_tok,
        out_tok=out_tok,
        call_duration_seconds=call_duration_seconds,
    )["total_cost_usd"]


_HTTP_CLIENTS_BY_LOOP: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = (
    weakref.WeakKeyDictionary()
)


def _get_shared_http_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _HTTP_CLIENTS_BY_LOOP.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(timeout=2.0)
        _HTTP_CLIENTS_BY_LOOP[loop] = client
    return client


async def _fetch_active_addendum(backend_url: str) -> str:
    try:
        client = _get_shared_http_client()
        resp = await client.get(f"{backend_url}/api/config/active")
        if resp.status_code == 200:
            return str(resp.json().get("prompt_addendum", ""))
    except Exception:
        pass
    return ""


async def _post_json(url: str, payload: dict[str, Any]) -> None:
    op_key = os.getenv("OPERATOR_KEY", "veridesk-op-demo").strip() or "veridesk-op-demo"
    try:
        client = _get_shared_http_client()
        await client.post(url, json=payload, headers={"X-Operator-Key": op_key})
    except Exception:
        pass


@server.rtc_session(agent_name=os.getenv("VERIDESK_AGENT_NAME", "veridesk-concierge"))
async def entrypoint(ctx: JobContext) -> None:
    await ctx.connect()

    backend_url = os.getenv("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
    mcp_url = os.getenv("MCP_URL", f"{backend_url}/mcp")

    session_token = f"room-{ctx.room.name}"
    is_standby = False
    if ctx.job.metadata:
        try:
            meta = json.loads(ctx.job.metadata)
            session_token = meta.get("session_token") or session_token
            is_standby = bool(meta.get("standby"))
        except Exception:
            pass

    speech_provider, llm_provider = resolve_effective_providers()
    prewarmed_vad = ctx.proc.userdata.get("vad") if hasattr(ctx, "proc") and hasattr(ctx.proc, "userdata") else None
    breaker = ProviderCircuitBreaker(cooldown_seconds=60.0)
    vad_inst, turn_handling = build_vad_and_turn_handling(speech_provider, prewarmed_vad=prewarmed_vad)
    stt_inst = build_resilient_stt(
        breaker,
        speech_provider=speech_provider,
        prewarmed_vad=prewarmed_vad if prewarmed_vad is not None else load_fast_vad(),
    )
    tts_inst = build_resilient_tts(breaker, speech_provider=speech_provider)
    prewarmed_chain = None
    running_loop = asyncio.get_running_loop()
    if hasattr(ctx, "proc") and hasattr(ctx.proc, "userdata"):
        ud = ctx.proc.userdata
        bound_loop = ud.get("llm_chain_loop")
        if ud.get("llm_chain") and ud.get("llm_chain_provider") == llm_provider and bound_loop in (None, running_loop):
            prewarmed_chain = ud["llm_chain"]
            ud["llm_chain_loop"] = running_loop
    if prewarmed_chain is not None:
        primary_llm_name, primary_llm_inst, fallback_llms = prewarmed_chain
    else:
        primary_llm_name, primary_llm_inst, fallback_llms = build_llm_chain(breaker, llm_provider=llm_provider)

    # Prewarm TTS WebSocket & LLM HTTP connection pools during standby with zero billable tokens.
    warm_tts_pool(tts_inst)
    prewarm_llm = getattr(primary_llm_inst, "prewarm", None)
    if callable(prewarm_llm):
        try:
            prewarm_llm()
        except Exception:
            pass
    addendum = await _fetch_active_addendum(backend_url)

    mcp_toolset = MCPToolset(
        id="clinic-mcp",
        mcp_server=MCPServerHTTP(
            url=mcp_url,
            headers={"Authorization": f"Bearer {session_token}"},
            allowed_tools=ALLOWED_MCP_TOOLS,
            client_session_timeout_seconds=10.0,
        ),
        tool_options={
            # Mutating actions must not trigger duplicate invocations or unsafe retries.
            "book_appointment": MCPToolOptions(flags=ToolFlag.NONE, on_duplicate="reject", duplicate_scope="name_and_args"),
            "reschedule_appointment": MCPToolOptions(flags=ToolFlag.NONE, on_duplicate="reject", duplicate_scope="name_and_args"),
            "cancel_appointment": MCPToolOptions(flags=ToolFlag.NONE, on_duplicate="reject", duplicate_scope="name_and_args"),
        },
    )

    call_started_at = time.monotonic()
    latencies_ms: list[float] = []
    usage_totals: dict[str, Any] = {
        "stt_seconds": 0.0,
        "tts_chars": 0,
        "llm_input_tokens": 0,
        "llm_cached_tokens": 0,
        "llm_output_tokens": 0,
    }
    turn_timing: dict[str, Any] = {
        "user_ended_at": None,
        "stt_ms": None,
        "eou_ms": None,
        "llm_ttft_ms": None,
        "mcp_db_ms": None,
        "tts_ttfb_ms": None,
        "prompt_cached_tokens": 0,
    }

    def emit_telemetry(
        event_type: str,
        payload: dict[str, Any],
        turn_id: int,
        *,
        publish_room: bool = True,
    ) -> None:
        asyncio.create_task(
            _post_json(
                f"{backend_url}/api/internal/session/{session_token}/event",
                {"event_type": event_type, "payload": payload, "turn_id": turn_id},
            )
        )
        if not publish_room:
            return
        packet = json.dumps(
            {
                "id": int(time.time() * 1000),
                "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "turn_id": turn_id,
                "event_type": event_type,
                "payload": payload,
            }
        ).encode("utf-8")
        asyncio.create_task(ctx.room.local_participant.publish_data(packet, topic="veridesk.telemetry"))

    async def _create_safe_mode_ticket(reason: str) -> None:
        await _post_json(
            f"{backend_url}/api/internal/session/{session_token}/fallback-ticket",
            {
                "reason": reason[:200],
                "intent": "llm_fallback_callback",
                "source": "LLM_FALLBACK",
                "summary_points": [
                    "Automatic Safe-Mode triggered after primary & fallback LLMs failed",
                    reason[:160],
                ],
            },
        )

    agent = ClinicConcierge(
        tools=[mcp_toolset],
        prompt_addendum=addendum,
        on_telemetry=emit_telemetry,
        circuit_breaker=breaker,
        primary_llm_name=primary_llm_name,
        fallback_llms=fallback_llms,
        on_safe_mode_fallback=_create_safe_mode_ticket,
        wait_until_caller_ready=ctx.wait_for_participant,
        greeting_delay_seconds=0.0 if is_standby else 0.2,
        standby=is_standby,
    )
    effective_turn_handling = {
        **turn_handling,
        "preemptive_generation": {
            **(turn_handling.get("preemptive_generation") or {}),
            "enabled": True,
            "preemptive_tts": True,
        },
    }
    session = AgentSession(
        stt=stt_inst,
        vad=vad_inst,
        llm=primary_llm_inst,
        tts=tts_inst,
        turn_handling=effective_turn_handling,
        preemptive_generation=True,
        aec_warmup_duration=0.0,
        max_tool_steps=5,
    )
    room_options = room_io.RoomOptions(
        audio_input=room_io.AudioInputOptions(pre_connect_audio=False),
        audio_output=room_io.AudioOutputOptions(sample_rate=24000, num_channels=1),
        text_output=room_io.TextOutputOptions(sync_transcription=True, transcription_speed_factor=1.0),
    )

    call_activated_ev = asyncio.Event()
    room_disconnected_ev = asyncio.Event()
    session_started = False
    if not is_standby:
        call_activated_ev.set()

    def _wake_standby_call() -> None:
        nonlocal call_started_at
        if not call_activated_ev.is_set():
            call_started_at = time.monotonic()
            agent.standby = False
            agent.greeting_delay_seconds = 0.0
            call_activated_ev.set()
        elif session_started and agent.standby:
            agent.activate_call()

    @ctx.room.on("disconnected")
    def _on_room_disconnected(*_args: Any) -> None:
        room_disconnected_ev.set()

    @ctx.room.on("track_published")
    @ctx.room.on("track_subscribed")
    def _on_remote_track_activity(*args: Any) -> None:
        # "track_published" emits (pub, participant); "track_subscribed" emits (track, pub, participant).
        if is_standby and not call_activated_ev.is_set():
            if any(getattr(item, "source", None) == rtc.TrackSource.SOURCE_MICROPHONE for item in args):
                _wake_standby_call()

    if hasattr(stt_inst, "on"):
        try:
            @stt_inst.on("stt_availability_changed")
            def _on_stt_avail(ev: Any) -> None:
                prov = getattr(getattr(ev, "stt", None), "provider", "sarvam_stt")
                key = "sarvam_stt" if "sarvam" in str(prov).lower() else "deepgram_stt"
                avail = bool(getattr(ev, "available", True))
                if not avail:
                    breaker.record_failure(key, error="stt_unavailable", open_immediately=True)
                    emit_telemetry("provider_fallback", {"tier": "stt", "from": key, "to": "deepgram_stt"}, agent.turn_id)
                else:
                    breaker.record_success(key)
        except Exception:
            pass

    if hasattr(tts_inst, "on"):
        try:
            @tts_inst.on("tts_availability_changed")
            def _on_tts_avail(ev: Any) -> None:
                prov = getattr(getattr(ev, "tts", None), "provider", "sarvam_tts")
                key = "sarvam_tts" if "sarvam" in str(prov).lower() else "deepgram_tts"
                avail = bool(getattr(ev, "available", True))
                if not avail:
                    breaker.record_failure(key, error="tts_unavailable", open_immediately=True)
                    emit_telemetry("provider_fallback", {"tier": "tts", "from": key, "to": "deepgram_tts"}, agent.turn_id)
                else:
                    breaker.record_success(key)
        except Exception:
            pass

    seen_ui_inputs: set[str] = set()

    @ctx.room.on("data_received")
    def _on_room_data(packet: Any) -> None:
        topic = getattr(packet, "topic", None)
        if topic not in ("veridesk.user_input", "veridesk.control"):
            return
        try:
            data = json.loads(bytes(getattr(packet, "data", b"")).decode("utf-8"))
        except Exception:
            return
        if data.get("type") == "call_activate":
            _wake_standby_call()
            return
        if data.get("type") == "call_hold":
            held = bool(data.get("on_hold"))
            agent.set_hold(held)
            try:
                if hasattr(session, "output") and hasattr(session.output, "set_audio_enabled"):
                    session.output.set_audio_enabled(not held)
            except Exception:
                pass
            emit_telemetry("call_hold", {"on_hold": held}, agent.turn_id)
            return
        if topic != "veridesk.user_input":
            return
        txt = str(data.get("text") or "").strip()
        sel_id = str(data.get("selection_id") or txt)
        if not txt or sel_id in seen_ui_inputs:
            return
        seen_ui_inputs.add(sel_id)
        _wake_standby_call()
        agent.note_caller_activity()
        emit_telemetry("transcript", {"role": "user", "text": txt}, agent.turn_id)
        if session_started and hasattr(session, "generate_reply"):
            asyncio.create_task(session.generate_reply(user_input=txt))

    @session.on("metrics_collected")
    def _on_metrics_collected(ev: Any) -> None:
        m = getattr(ev, "metrics", None)
        if m is None:
            return
        if isinstance(m, metrics.EOUMetrics):
            turn_timing["eou_ms"] = round(float(m.end_of_utterance_delay) * 1000.0, 1)
            turn_timing["stt_ms"] = round(float(m.transcription_delay) * 1000.0, 1)
        elif isinstance(m, metrics.STTMetrics) and turn_timing["stt_ms"] is None:
            if getattr(m, "duration", 0.0) > 0:
                turn_timing["stt_ms"] = round(float(m.duration) * 1000.0, 1)
        elif isinstance(m, metrics.LLMMetrics):
            if not getattr(m, "cancelled", False):
                turn_timing["llm_ttft_ms"] = round(float(m.ttft) * 1000.0, 1)
                turn_timing["prompt_cached_tokens"] = int(getattr(m, "prompt_cached_tokens", 0) or 0)
        elif isinstance(m, metrics.TTSMetrics):
            if not getattr(m, "cancelled", False):
                turn_timing["tts_ttfb_ms"] = round(float(m.ttfb) * 1000.0, 1)

    user_is_speaking = False

    @session.on("user_state_changed")
    def _on_user_state(ev: Any) -> None:
        nonlocal user_is_speaking
        old_st = getattr(ev, "old_state", None)
        new_st = getattr(ev, "new_state", None)
        if new_st == "speaking":
            user_is_speaking = True
            agent.user_is_speaking = True
            agent.note_caller_activity()
        elif old_st == "speaking" and new_st == "listening":
            user_is_speaking = False
            agent.user_is_speaking = False
            agent.note_caller_activity()
            turn_timing["user_ended_at"] = time.perf_counter()
            turn_timing["llm_ttft_ms"] = None
            turn_timing["mcp_db_ms"] = None
            turn_timing["tts_ttfb_ms"] = None

    @session.on("agent_state_changed")
    def _on_agent_state(ev: Any) -> None:
        new_st = getattr(ev, "new_state", None)
        agent.agent_is_speaking = new_st in ("speaking", "thinking")
        if new_st == "listening":
            turn_timing["user_ended_at"] = None
            if agent.idle_nudge_stage == 0:
                agent.last_caller_activity_at = time.monotonic()
            warm_tts_pool(tts_inst)
        if new_st == "speaking" and turn_timing["user_ended_at"] is not None:
            turn_ms = round((time.perf_counter() - turn_timing["user_ended_at"]) * 1000.0, 1)
            turn_timing["user_ended_at"] = None
            latencies_ms.append(turn_ms)
            emit_telemetry(
                "latency",
                {
                    "turn_ms": turn_ms,
                    "stt_ms": turn_timing["stt_ms"],
                    "eou_ms": turn_timing["eou_ms"],
                    "llm_ttft_ms": turn_timing["llm_ttft_ms"],
                    "mcp_db_ms": turn_timing["mcp_db_ms"],
                    "tts_ttfb_ms": turn_timing["tts_ttfb_ms"],
                    "prompt_cached_tokens": turn_timing["prompt_cached_tokens"],
                },
                agent.turn_id,
            )
            asyncio.create_task(_sync_session_usage(is_final=False))

    active_stt_seg_id: str | None = None
    last_final_stt_seg_id: str | None = None
    last_final_stt_norm: str = ""
    last_final_stt_at: float = 0.0

    @session.on("user_input_transcribed")
    def _on_user_transcribed(ev: Any) -> None:
        nonlocal active_stt_seg_id, last_final_stt_seg_id, last_final_stt_norm, last_final_stt_at
        text = str(getattr(ev, "transcript", "") or "").strip()
        if not text:
            return
        agent.note_caller_activity()
        is_final = bool(getattr(ev, "is_final", False))
        item_id = getattr(ev, "item_id", None)
        if item_id:
            seg_id = str(item_id)
        else:
            if not active_stt_seg_id:
                active_stt_seg_id = f"stt-{agent.turn_id}-{int(time.time() * 1000)}"
            seg_id = active_stt_seg_id

        stt_lang = getattr(ev, "language", None)
        detected_lang = detect_language(text, stt_lang=str(stt_lang) if stt_lang else None)
        prev_lang = agent.caller_language
        agent.caller_language = detected_lang
        if detected_lang != prev_lang:
            emit_telemetry("language_detected", {"language": detected_lang, "source": "stt"}, agent.turn_id)
            apply_tts_language_routing(tts_inst, speech_provider, detected_lang)

        emit_telemetry(
            "transcript",
            {
                "role": "user",
                "text": text,
                "language": detected_lang,
                "segment_id": seg_id,
                "final": is_final,
            },
            agent.turn_id,
        )
        if is_final:
            last_final_stt_seg_id = seg_id
            last_final_stt_norm = " ".join(text.lower().split())
            last_final_stt_at = time.monotonic()
            active_stt_seg_id = None

    @session.on("conversation_item_added")
    def _on_item(ev: Any) -> None:
        nonlocal last_final_stt_seg_id, last_final_stt_norm
        item = getattr(ev, "item", None)
        if item is not None and hasattr(item, "role") and hasattr(item, "text_content"):
            text = item.text_content or ""
            if text and item.role in ("user", "assistant"):
                seg_id = getattr(item, "id", None)
                if item.role == "user":
                    item_lang = detect_language(text)
                    if item_lang != agent.caller_language:
                        agent.caller_language = item_lang
                        emit_telemetry("language_detected", {"language": item_lang, "source": "nlu"}, agent.turn_id)
                        apply_tts_language_routing(tts_inst, speech_provider, item_lang)
                    norm_item = " ".join(text.lower().split())
                    already_emitted_stt = bool(
                        last_final_stt_seg_id
                        and norm_item
                        and norm_item == last_final_stt_norm
                        and (time.monotonic() - last_final_stt_at) < 12.0
                    )
                    seg_id = str(last_final_stt_seg_id or seg_id or f"usr-{agent.turn_id}-{int(time.time() * 1000)}")
                    last_final_stt_seg_id = None
                    last_final_stt_norm = ""
                    if not already_emitted_stt:
                        emit_telemetry(
                            "transcript",
                            {
                                "role": "user",
                                "text": text,
                                "language": item_lang,
                                "segment_id": seg_id,
                                "final": True,
                            },
                            agent.turn_id,
                        )
                else:
                    item_lang = detect_language(text) if any("\u0900" <= ch <= "\u097f" for ch in text) else agent.caller_language
                    seg_id = str(seg_id or f"ast-{agent.turn_id}-{int(time.time() * 1000)}")
                    # Persist assistant text to DB only; live UI receives audio-synchronized text strictly via lk.transcription.
                    emit_telemetry(
                        "transcript",
                        {
                            "role": "assistant",
                            "text": text,
                            "language": item_lang,
                            "segment_id": seg_id,
                            "final": True,
                        },
                        agent.turn_id,
                        publish_room=False,
                    )
            if item.role == "assistant" and len(agent.chat_ctx.items) > 10:
                # Prune persisted agent context right after assistant turn so next preemptive_generation matches cleanly.
                asyncio.create_task(
                    agent.update_chat_ctx(
                        prune_chat_context(agent.chat_ctx, agent.workflow_state, max_items=8),
                        exclude_invalid_function_calls=True,
                    )
                )

    @session.on("function_tools_executed")
    def _on_tools(ev: Any) -> None:
        agent.note_caller_activity()
        if agent.last_tool_started_at is not None:
            mcp_ms = round((time.perf_counter() - agent.last_tool_started_at) * 1000.0, 1)
            turn_timing["mcp_db_ms"] = round((turn_timing["mcp_db_ms"] or 0.0) + mcp_ms, 1)
            agent.last_tool_started_at = None
        for call, out in ev.zipped():
            parsed = agent.record_tool_outcome(call.name, out.output)
            emit_telemetry(
                "tool_result",
                {"tool": call.name, "output": parsed, "mcp_db_ms": turn_timing["mcp_db_ms"]},
                agent.turn_id,
            )

    @session.on("session_usage_updated")
    def _on_usage(ev: Any) -> None:
        u = ev.usage
        stt_s = 0.0
        tts_c = 0
        in_t = 0
        cached_t = 0
        out_t = 0
        for item in u.model_usage:
            if isinstance(item, STTModelUsage):
                stt_s += float(item.audio_duration)
            elif isinstance(item, TTSModelUsage):
                tts_c += int(item.characters_count)
            elif isinstance(item, LLMModelUsage):
                in_t += int(item.input_tokens)
                cached_t += int(item.input_cached_tokens)
                out_t += int(item.output_tokens)
        usage_totals.update(
            {
                "stt_seconds": round(stt_s, 2),
                "tts_chars": tts_c,
                "llm_input_tokens": in_t,
                "llm_cached_tokens": cached_t,
                "llm_output_tokens": out_t,
            }
        )
        asyncio.create_task(_sync_session_usage(is_final=False))

    async def _sync_session_usage(*, is_final: bool) -> None:
        sorted_lat = sorted(latencies_ms)
        p50 = round(sorted_lat[len(sorted_lat) // 2], 1) if sorted_lat else None
        p95 = round(sorted_lat[min(len(sorted_lat) - 1, int(0.95 * (len(sorted_lat) - 1)))], 1) if sorted_lat else None
        breakdown = _estimate_cost_breakdown(
            speech_provider,
            llm_provider,
            usage_totals["stt_seconds"],
            usage_totals["tts_chars"],
            usage_totals["llm_input_tokens"],
            usage_totals["llm_cached_tokens"],
            usage_totals["llm_output_tokens"],
            call_duration_seconds=max(0.0, time.monotonic() - call_started_at),
        )
        cost = breakdown["total_cost_usd"]
        resolved = 1 if agent.workflow_state.get("phase") in ("DB_VERIFIED", "HANDED_OFF") else 0
        if is_final and not resolved and len(latencies_ms) > 0:
            resolved = 1
        emit_telemetry("cost_breakdown", breakdown, agent.turn_id)
        await _post_json(
            f"{backend_url}/api/internal/session/{session_token}/usage",
            {
                **usage_totals,
                "total_cost_usd": cost,
                "p50_latency_ms": p50,
                "p95_latency_ms": p95,
                "resolved": resolved,
                "resolution_type": agent.turn_handoff_status or ("AUTO_RESOLVED" if resolved else ("IN_PROGRESS" if not is_final else "UNRESOLVED")),
                "status": "ACTIVE" if not is_final else ("HANDED_OFF" if agent.turn_handoff_status else ("RESOLVED" if resolved else "FAILED")),
                "final": is_final,
            },
        )

    async def _flush_final_usage() -> None:
        await _sync_session_usage(is_final=True)

    watcher_closed = False

    async def _stuck_tool_watcher() -> None:
        """Watch for tools hung >11s (past 10s MCP timeout), trigger calm fallback once, and reconcile safely."""
        handled_started_at: float | None = None
        while not watcher_closed:
            await asyncio.sleep(0.5)
            started_at = agent.last_tool_started_at
            if started_at is None or started_at == handled_started_at:
                continue
            if (time.perf_counter() - started_at) <= 11.0:
                continue

            handled_started_at = started_at
            same_key = agent.turn_last_idempotency_key or agent.workflow_state.get("last_idempotency_key")
            agent.speak_slow_fallback_once()

            if same_key:
                reconcile_instr = (
                    f"The previous clinic tool call timed out. Call get_operation_status with the exact same "
                    f"idempotency_key '{same_key}' (NEVER mint a new idempotency key and NEVER retry book, reschedule, or cancel). "
                    "If the operation is still unknown or failed, call create_handoff_ticket."
                )
            else:
                reconcile_instr = (
                    "The previous clinic tool call timed out. Do NOT claim any booking succeeded and NEVER mint a new "
                    "idempotency key; call create_handoff_ticket so the clinic desk can assist."
                )

            reconcile_failed = False
            try:
                await asyncio.wait_for(session.generate_reply(instructions=reconcile_instr), timeout=15.0)
            except Exception:
                reconcile_failed = True
            finally:
                if agent.last_tool_started_at == handled_started_at:
                    agent.last_tool_started_at = None

            if reconcile_failed or (not agent.turn_handoff_status and not agent.turn_db_verified):
                emit_telemetry(
                    "escalation_needed",
                    {"reason": "stuck_tool_timeout", "idempotency_key": same_key},
                    agent.turn_id,
                )
                honest_line = agent._honest_slow_error_sentence()
                if not agent.on_hold:
                    try:
                        session.say(honest_line, add_to_chat_ctx=False, allow_interruptions=True)
                    except Exception:
                        pass

    async def _idle_silence_watcher() -> None:
        """Gently nudge silent callers after 15s and gracefully close on second 15s inactivity to save quota."""
        while not watcher_closed:
            await asyncio.sleep(0.5)
            if watcher_closed:
                continue
            if agent.standby or agent.on_hold:
                agent.last_caller_activity_at = time.monotonic()
                continue
            if user_is_speaking or agent.agent_is_speaking or agent.last_tool_started_at is not None:
                continue
            elapsed = time.monotonic() - agent.last_caller_activity_at
            if agent.idle_nudge_stage == 0 and elapsed >= IDLE_NUDGE_FIRST_SECONDS:
                agent.idle_nudge_stage = 1
                agent.last_caller_activity_at = time.monotonic()
                emit_telemetry("idle_nudge", {"stage": 1, "elapsed_s": round(elapsed, 1)}, agent.turn_id)
                if not agent.on_hold:
                    try:
                        session.say(agent.idle_nudge_phrase(), add_to_chat_ctx=False, allow_interruptions=True)
                    except Exception:
                        pass
            elif agent.idle_nudge_stage == 1 and elapsed >= IDLE_NUDGE_SECOND_SECONDS:
                agent.idle_nudge_stage = 2
                emit_telemetry("idle_disconnect", {"stage": 2, "reason": "caller_idle_timeout"}, agent.turn_id)
                if not agent.on_hold:
                    try:
                        session.say(agent.idle_disconnect_phrase(), add_to_chat_ctx=False, allow_interruptions=True)
                    except Exception:
                        pass
                await asyncio.sleep(3.5)
                if agent.idle_nudge_stage == 2 and not watcher_closed:
                    try:
                        await session.aclose()
                    except Exception:
                        pass
                    try:
                        await ctx.room.disconnect()
                    except Exception:
                        pass
                    break

    async def _tts_keepalive_watcher() -> None:
        """Keep Deepgram Flux TTS pooled WebSocket warm and recycle stale idle connections cleanly."""
        while not watcher_closed:
            await asyncio.sleep(20.0)
            if watcher_closed or agent.agent_is_speaking:
                continue
            warm_tts_pool(tts_inst, max_age_secs=40.0)

    watcher_task = asyncio.create_task(_stuck_tool_watcher())
    idle_watcher_task = asyncio.create_task(_idle_silence_watcher())
    tts_keepalive_task = asyncio.create_task(_tts_keepalive_watcher())

    async def _shutdown_cleanup() -> None:
        nonlocal watcher_closed
        watcher_closed = True
        agent.cancel_pending_welcome()
        for task in (watcher_task, idle_watcher_task, tts_keepalive_task):
            if not task.done():
                task.cancel()
        if session_started or len(latencies_ms) > 0:
            await _flush_final_usage()

    @session.on("close")
    def _on_close(_ev: Any) -> None:
        nonlocal watcher_closed
        watcher_closed = True
        agent.cancel_pending_welcome()
        for task in (watcher_task, idle_watcher_task, tts_keepalive_task):
            if not task.done():
                task.cancel()
        if session_started or len(latencies_ms) > 0:
            asyncio.create_task(_flush_final_usage())

    ctx.add_shutdown_callback(_shutdown_cleanup)

    if is_standby:
        for remote_p in ctx.room.remote_participants.values():
            for pub in remote_p.track_publications.values():
                if getattr(pub, "source", None) == rtc.TrackSource.SOURCE_MICROPHONE:
                    _wake_standby_call()
                    break
            if call_activated_ev.is_set():
                break

    if is_standby and not call_activated_ev.is_set():
        activate_wait = asyncio.create_task(call_activated_ev.wait())
        disconnect_wait = asyncio.create_task(room_disconnected_ev.wait())
        try:
            done, pending = await asyncio.wait(
                [activate_wait, disconnect_wait],
                return_when=asyncio.FIRST_COMPLETED,
            )
            for p in pending:
                p.cancel()
            if disconnect_wait in done and not call_activated_ev.is_set():
                watcher_closed = True
                for task in (watcher_task, idle_watcher_task, tts_keepalive_task):
                    if not task.done():
                        task.cancel()
                return
        except asyncio.CancelledError:
            watcher_closed = True
            for task in (watcher_task, idle_watcher_task, tts_keepalive_task):
                if not task.done():
                    task.cancel()
            return

    # Wake from standby: ensure pooled TTS WebSockets (e.g. Deepgram Flux TTSv2) are fresh & preconnected.
    if is_standby:
        warm_tts_pool(tts_inst, max_age_secs=40.0)

    session_started = True
    call_started_at = time.monotonic()
    agent.last_caller_activity_at = call_started_at
    await session.start(agent=agent, room=ctx.room, room_options=room_options)


if __name__ == "__main__":
    cli.run_app(server)
