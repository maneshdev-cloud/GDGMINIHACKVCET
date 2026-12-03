"""LiveKit Agents entrypoint connecting WebRTC audio, MCPToolset, and live telemetry."""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

import httpx
from dotenv import load_dotenv
from livekit.agents import AgentServer, AgentSession, JobContext, cli
from livekit.agents.llm.mcp import MCPServerHTTP, MCPToolOptions, MCPToolset
from livekit.agents.llm.tool_context import ToolFlag
from livekit.agents.metrics.usage import LLMModelUsage, STTModelUsage, TTSModelUsage

from agent.concierge import ClinicConcierge
from agent.providers import (
    build_llm,
    build_stt,
    build_tts,
    build_vad_and_turn_handling,
    resolve_effective_providers,
)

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
    "verify_caller",
    "list_available_slots",
    "list_my_appointments",
    "book_appointment",
    "reschedule_appointment",
    "cancel_appointment",
    "get_operation_status",
    "create_handoff_ticket",
]

# Approximate per-unit variable prices (USD) for live Cost per Resolved Call observability.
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
}

server = AgentServer()


def _estimate_cost_usd(
    speech_provider: str,
    llm_provider: str,
    stt_seconds: float,
    tts_chars: int,
    in_tok: int,
    cached_tok: int,
    out_tok: int,
) -> float:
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
    return round(stt_cost + tts_cost + llm_cost, 6)


async def _fetch_active_addendum(backend_url: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get(f"{backend_url}/api/config/active")
            if resp.status_code == 200:
                return str(resp.json().get("prompt_addendum", ""))
    except Exception:
        pass
    return ""


async def _post_json(url: str, payload: dict[str, Any]) -> None:
    op_key = os.getenv("OPERATOR_KEY", "veridesk-op-demo").strip() or "veridesk-op-demo"
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            await client.post(url, json=payload, headers={"X-Operator-Key": op_key})
    except Exception:
        pass


@server.rtc_session(agent_name=os.getenv("VERIDESK_AGENT_NAME", "veridesk-concierge"))
async def entrypoint(ctx: JobContext) -> None:
    await ctx.connect()

    backend_url = os.getenv("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
    mcp_url = os.getenv("MCP_URL", f"{backend_url}/mcp")

    session_token = f"room-{ctx.room.name}"
    if ctx.job.metadata:
        try:
            meta = json.loads(ctx.job.metadata)
            session_token = meta.get("session_token") or session_token
        except Exception:
            pass

    speech_provider, llm_provider = resolve_effective_providers()
    vad_inst, turn_handling = build_vad_and_turn_handling(speech_provider)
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

    latencies_ms: list[float] = []
    usage_totals: dict[str, Any] = {
        "stt_seconds": 0.0,
        "tts_chars": 0,
        "llm_input_tokens": 0,
        "llm_cached_tokens": 0,
        "llm_output_tokens": 0,
    }
    turn_timing: dict[str, float | None] = {"user_ended_at": None}

    def emit_telemetry(event_type: str, payload: dict[str, Any], turn_id: int) -> None:
        asyncio.create_task(
            _post_json(
                f"{backend_url}/api/internal/session/{session_token}/event",
                {"event_type": event_type, "payload": payload, "turn_id": turn_id},
            )
        )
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

    agent = ClinicConcierge(tools=[mcp_toolset], prompt_addendum=addendum, on_telemetry=emit_telemetry)
    session = AgentSession(
        stt=build_stt(speech_provider),
        vad=vad_inst,
        llm=build_llm(llm_provider),
        tts=build_tts(speech_provider),
        turn_handling=turn_handling,
    )

    @session.on("user_state_changed")
    def _on_user_state(ev: Any) -> None:
        if getattr(ev, "old_state", None) == "speaking" and getattr(ev, "new_state", None) == "listening":
            turn_timing["user_ended_at"] = time.perf_counter()

    @session.on("agent_state_changed")
    def _on_agent_state(ev: Any) -> None:
        if getattr(ev, "new_state", None) == "speaking" and turn_timing["user_ended_at"] is not None:
            turn_ms = round((time.perf_counter() - turn_timing["user_ended_at"]) * 1000.0, 1)
            turn_timing["user_ended_at"] = None
            latencies_ms.append(turn_ms)
            emit_telemetry("latency", {"turn_ms": turn_ms}, agent.turn_id)

    @session.on("conversation_item_added")
    def _on_item(ev: Any) -> None:
        item = getattr(ev, "item", None)
        if item is not None and hasattr(item, "role") and hasattr(item, "text_content"):
            text = item.text_content or ""
            if text and item.role in ("user", "assistant"):
                emit_telemetry("transcript", {"role": item.role, "text": text}, agent.turn_id)

    @session.on("function_tools_executed")
    def _on_tools(ev: Any) -> None:
        for call, out in ev.zipped():
            parsed = agent.record_tool_outcome(call.name, out.output)
            emit_telemetry("tool_result", {"tool": call.name, "output": parsed}, agent.turn_id)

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

    async def _flush_final_usage() -> None:
        sorted_lat = sorted(latencies_ms)
        p50 = round(sorted_lat[len(sorted_lat) // 2], 1) if sorted_lat else None
        p95 = round(sorted_lat[min(len(sorted_lat) - 1, int(0.95 * (len(sorted_lat) - 1)))], 1) if sorted_lat else None
        cost = _estimate_cost_usd(
            speech_provider,
            llm_provider,
            usage_totals["stt_seconds"],
            usage_totals["tts_chars"],
            usage_totals["llm_input_tokens"],
            usage_totals["llm_cached_tokens"],
            usage_totals["llm_output_tokens"],
        )
        resolved = 1 if agent.workflow_state.get("phase") in ("DB_VERIFIED", "HANDED_OFF") or len(latencies_ms) > 0 else 0
        await _post_json(
            f"{backend_url}/api/internal/session/{session_token}/usage",
            {
                **usage_totals,
                "total_cost_usd": cost,
                "p50_latency_ms": p50,
                "p95_latency_ms": p95,
                "resolved": resolved,
                "resolution_type": agent.turn_handoff_status or ("AUTO_RESOLVED" if resolved else "UNRESOLVED"),
                "status": "HANDED_OFF" if agent.turn_handoff_status else ("RESOLVED" if resolved else "FAILED"),
            },
        )

    @session.on("close")
    def _on_close(_ev: Any) -> None:
        asyncio.create_task(_flush_final_usage())

    ctx.add_shutdown_callback(_flush_final_usage)
    await session.start(agent=agent, room=ctx.room)


if __name__ == "__main__":
    cli.run_app(server)
