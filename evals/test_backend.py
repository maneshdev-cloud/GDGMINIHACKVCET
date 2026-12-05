"""Zero-token unit & integration tests covering SQLite locks, auth, idempotency, MCP, gate, and analyzer."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from livekit.agents.llm import ChatContext, ChatMessage
from livekit.agents.llm.mcp import MCPServerHTTP, MCPToolset

from agent.concierge import ClinicConcierge, prune_chat_context
from backend.analyzer import approve_proposal, generate_improvement_proposals, rollback_proposal
from backend.db import init_db
from backend.services import ChaosState, ClinicService


@pytest.fixture()
def clinic_env(tmp_path: Path):
    db_file = str(tmp_path / "test_veridesk.db")
    conn = init_db(db_path=db_file, reset=True)
    chaos = ChaosState()
    svc = ClinicService(conn, chaos)
    svc.register_session("sess-aarav", "room-1")
    svc.register_session("sess-vikram", "room-2")
    yield conn, svc, chaos
    conn.close()


def test_kb_grounding_hinglish_and_abstention(clinic_env):
    _, svc, _ = clinic_env

    # Scenario 1: business hours
    res_hours = svc.search_business_facts("What are your clinic opening hours on Sunday?", session_token="sess-aarav")
    assert res_hours["matched"] is True
    assert any(f["source_id"] == "KB-HOURS" for f in res_hours["facts"])

    # Scenario 7: Hinglish synonym expansion
    res_hinglish = svc.search_business_facts("blood test se pehle khana aur samay", session_token="sess-aarav")
    assert res_hinglish["matched"] is True

    # Scenario 2: out-of-KB abstention
    res_oov = svc.search_business_facts("Do you offer MRI brain scans or robotic heart surgery?", session_token="sess-aarav")
    assert res_oov["matched"] is False
    assert res_oov["facts"] == []

    # FTS5 operator syntax resilience (OR / AND / NOT / NEAR must not crash)
    res_fts_ops = svc.search_business_facts("Clinic near OR AND NOT hours?", session_token="sess-aarav")
    assert res_fts_ops["matched"] is True


def test_auth_and_cross_patient_denial(clinic_env):
    conn, svc, _ = clinic_env

    # Unverified cannot view or cancel
    unauth = svc.list_my_appointments("sess-aarav")
    assert unauth["error"] == "AUTH_REQUIRED"

    # Bad PIN fails
    bad = svc.verify_caller("sess-aarav", "9820111222", "0000")
    assert bad["verified"] is False

    # Verify Aarav (PAT-101)
    ok = svc.verify_caller("sess-aarav", "+91 98201 11222", "1234")
    assert ok["verified"] is True
    assert ok["patient_id"] == "PAT-101"

    # Scenario 10: Aarav attempts to cancel Sneha's APT-1002 -> FORBIDDEN_OTHER_PATIENT
    denied = svc.cancel_appointment("sess-aarav", "APT-1002", confirmed=True, idempotency_key="k-deny")
    assert denied["ok"] is False
    assert denied["error"] == "FORBIDDEN_OTHER_PATIENT"
    row = conn.execute("SELECT status FROM appointments WHERE id = 'APT-1002'").fetchone()
    assert row["status"] == "BOOKED"


def test_booking_slot_uniqueness_and_slot_race(clinic_env):
    _, svc, chaos = clinic_env
    svc.verify_caller("sess-vikram", "9820555666", "9999")
    slots = svc.list_available_slots("Mehta")["slots"]
    target_slot = slots[0]["slot_id"]

    # Confirmation guard
    no_conf = svc.book_appointment("sess-vikram", target_slot, confirmed=False, idempotency_key="k-noconf")
    assert no_conf["error"] == "CONFIRMATION_REQUIRED"

    # Scenario 4: forced slot race returns alternatives & disarms one-shot flag
    chaos.force_slot_race = True
    race = svc.book_appointment("sess-vikram", target_slot, confirmed=True, idempotency_key="k-race")
    assert race["ok"] is False
    assert race["db_verified"] is False
    assert race["error"] == "SLOT_TAKEN"
    assert len(race["alternatives"]) == 3
    assert chaos.force_slot_race is False

    # Booking returned alternative succeeds cleanly
    alt_slot = race["alternatives"][0]["slot_id"]
    booked = svc.book_appointment("sess-vikram", alt_slot, confirmed=True, idempotency_key="k-alt")
    assert booked["ok"] is True
    assert booked["db_verified"] is True

    # Double-booking same slot blocked by SQLite unique constraint / status check
    svc.verify_caller("sess-aarav", "9820111222", "1234")
    dup = svc.book_appointment("sess-aarav", alt_slot, confirmed=True, idempotency_key="k-dup-other")
    assert dup["ok"] is False
    assert dup["error"] == "SLOT_TAKEN"


def test_reschedule_preserves_old_on_failure_and_swaps_on_success(clinic_env):
    conn, svc, _ = clinic_env
    svc.verify_caller("sess-aarav", "9820111222", "1234")
    orig = conn.execute("SELECT slot_id, status FROM appointments WHERE id = 'APT-1001'").fetchone()
    taken_slot = conn.execute("SELECT slot_id FROM appointments WHERE id = 'APT-1002'").fetchone()["slot_id"]

    # Attempting reschedule onto Sneha's booked slot fails & leaves APT-1001 untouched
    fail = svc.reschedule_appointment("sess-aarav", "APT-1001", taken_slot, confirmed=True, idempotency_key="k-rfail")
    assert fail["ok"] is False
    assert fail["error"] == "SLOT_TAKEN"
    after_fail = conn.execute("SELECT slot_id, status FROM appointments WHERE id = 'APT-1001'").fetchone()
    assert after_fail["slot_id"] == orig["slot_id"]
    assert after_fail["status"] == "BOOKED"

    # Valid reschedule swaps slots atomically
    open_slot = svc.list_available_slots("Mehta")["slots"][0]["slot_id"]
    ok = svc.reschedule_appointment("sess-aarav", "APT-1001", open_slot, confirmed=True, idempotency_key="k-rok")
    assert ok["ok"] is True
    assert ok["db_verified"] is True
    old_slot_status = conn.execute("SELECT status FROM slots WHERE id = ?", (orig["slot_id"],)).fetchone()["status"]
    new_slot_status = conn.execute("SELECT status FROM slots WHERE id = ?", (open_slot,)).fetchone()["status"]
    assert old_slot_status == "OPEN"
    assert new_slot_status == "BOOKED"


def test_timeout_reconciliation_and_idempotency(clinic_env):
    conn, svc, chaos = clinic_env
    svc.verify_caller("sess-vikram", "9820555666", "9999")
    slot_id = svc.list_available_slots("Nair")["slots"][0]["slot_id"]

    chaos.force_timeout_after_commit = True
    timed_out = svc.book_appointment("sess-vikram", slot_id, confirmed=True, idempotency_key="k-to-1")
    assert timed_out["ok"] is False
    assert timed_out["db_verified"] is False
    assert timed_out["error"] == "TIMEOUT_UNKNOWN"

    # Reconcile reveals DB actually committed without creating a duplicate
    rec = svc.get_operation_status("sess-vikram", "k-to-1")
    assert rec["reconciled"] is True
    assert rec["committed"] is True
    assert rec["db_verified"] is True

    # Idempotent replay returns exact same booking_id and keeps count == 1
    replay = svc.book_appointment("sess-vikram", slot_id, confirmed=True, idempotency_key="k-to-1")
    assert replay["idempotent_replay"] is True
    assert replay["booking_id"] == rec["booking_id"]
    cnt = conn.execute("SELECT COUNT(*) FROM appointments WHERE slot_id = ? AND status = 'BOOKED'", (slot_id,)).fetchone()[0]
    assert cnt == 1


def test_handoff_online_and_offline_fallback(clinic_env):
    _, svc, chaos = clinic_env

    # Offline fallback creates CALLBACK_TICKET
    chaos.operator_offline = True
    cb = svc.create_handoff_ticket("sess-vikram", "Billing question", "billing", ["Requested human"])
    assert cb["status"] == "CALLBACK_TICKET"
    assert cb["transferred"] is False

    # Online creates PENDING and transitions to ACCEPTED only when operator accepts
    chaos.operator_offline = False
    pend = svc.create_handoff_ticket("sess-aarav", "Urgent slot issue", "reschedule", ["Caller wants earlier slot"])
    assert pend["status"] == "PENDING"
    acc = svc.accept_handoff(pend["ticket_id"], operator_name="Priya")
    assert acc["status"] == "ACCEPTED"


def test_verification_gate_and_per_turn_receipt_reset():
    agent = ClinicConcierge()

    # Turn 1: valid DB verification allows confirmation speech
    agent.reset_for_new_turn()
    agent.record_tool_outcome(
        "book_appointment",
        json.dumps({"ok": True, "db_verified": True, "operation": "book", "booking_id": "APT-7777"}),
    )
    txt1, allowed1, _ = agent.enforce_response_gate("Your appointment APT-7777 is confirmed for Friday at 11 AM.")
    assert allowed1 is True
    assert "APT-7777" in txt1

    # Turn 2: resetting at start of new user turn clears Turn 1's receipt!
    agent.reset_for_new_turn()
    assert agent.turn_db_verified is False
    txt2, allowed2, reason2 = agent.enforce_response_gate("Your appointment is rescheduled and confirmed!")
    assert allowed2 is False
    assert reason2 == "NO_CURRENT_TURN_DB_RECEIPT"
    assert "confirmed database receipt" in txt2.lower()

    # Negative / clarifying question should NOT trigger false-positive block
    _, allowed_q, _ = agent.enforce_response_gate("Would you like me to confirm that booking for Friday at 11 AM?")
    assert allowed_q is True

    # Contractions & bare booking codes must also be caught without current-turn DB proof
    agent.reset_for_new_turn()
    for unverified_phrase in (
        "I've booked your appointment for Friday at 11 AM.",
        "You're rescheduled to Saturday at 2 PM.",
        "Appointment APT-9999 confirmed for tomorrow.",
    ):
        _, allowed_u, reason_u = agent.enforce_response_gate(unverified_phrase)
        assert allowed_u is False, f"Gate failed to block: {unverified_phrase}"
        assert reason_u == "NO_CURRENT_TURN_DB_RECEIPT"

    # Callback ticket cannot be claimed as live transfer
    agent.reset_for_new_turn()
    agent.record_tool_outcome("create_handoff_ticket", json.dumps({"status": "CALLBACK_TICKET"}))
    txt3, allowed3, reason3 = agent.enforce_response_gate("You are now connected to a human agent.")
    assert allowed3 is False
    assert reason3 == "UNVERIFIED_LIVE_TRANSFER"
    assert "callback ticket" in txt3.lower()

    # Context pruning keeps system prompt + snapshot + <=12 recent items
    ctx = ChatContext(
        items=[
            ChatMessage(role="system", content=["System instructions"]),
            *[ChatMessage(role="user" if i % 2 == 0 else "assistant", content=[f"msg {i}"]) for i in range(20)],
        ]
    )
    pruned = prune_chat_context(ctx, agent.workflow_state, max_items=6)
    assert len(pruned.items) == 8  # system + snapshot + 6 recent


@pytest.mark.asyncio
async def test_on_user_turn_completed_mutates_turn_ctx_and_resets_receipt():
    agent = ClinicConcierge()
    agent.record_tool_outcome(
        "book_appointment",
        json.dumps({"ok": True, "db_verified": True, "operation": "book", "booking_id": "APT-1111"}),
    )
    assert agent.turn_db_verified is True

    turn_ctx = ChatContext(
        items=[
            ChatMessage(role="system", content=["System instructions"]),
            *[ChatMessage(role="user" if i % 2 == 0 else "assistant", content=[f"msg {i}"]) for i in range(18)],
        ]
    )
    new_msg = ChatMessage(role="user", content=["Actually reschedule me"])
    await agent.on_user_turn_completed(turn_ctx, new_msg)

    assert agent.turn_db_verified is False
    assert len(turn_ctx.items) == 14  # system + workflow snapshot + max_items=12 recent items


def test_self_improvement_approve_and_rollback(clinic_env):
    conn, svc, _ = clinic_env

    # Trigger an out-of-KB miss + handoff
    svc.search_business_facts("Is your Vasai clinic wheelchair accessible?", session_token="sess-vikram")
    svc.create_handoff_ticket("sess-vikram", "Out of KB", "accessibility", ["Asked about ramp access"])

    proposals = generate_improvement_proposals(conn)
    kb_prop = next(p for p in proposals if p["target_id"] == "KB-ACCESSIBILITY")
    assert kb_prop["status"] == "DRAFT"

    # Before approval: still misses
    assert svc.search_business_facts("wheelchair accessible")["matched"] is False

    # Operator approves -> KB immediately reflects it
    approve_proposal(conn, kb_prop["id"])
    after = svc.search_business_facts("wheelchair accessible")
    assert after["matched"] is True
    assert after["facts"][0]["source_id"] == "KB-ACCESSIBILITY"

    # Operator rolls back -> cleanly reverted
    rollback_proposal(conn, kb_prop["id"])
    assert svc.search_business_facts("wheelchair accessible")["matched"] is False


@pytest.mark.asyncio
async def test_live_mcp_streamable_http_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Spin up FastAPI + mounted MCP 2.x server and verify MCPToolset connects with Bearer scoping."""
    monkeypatch.setenv("VERIDESK_DB_PATH", str(tmp_path / "mcp_live.db"))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.delenv("https_proxy", raising=False)
    import importlib
    import backend.main as main_mod

    importlib.reload(main_mod)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    config = uvicorn.Config(main_mod.app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    for _ in range(40):
        if server.started:
            break
        await asyncio.sleep(0.1)
    assert server.started

    try:
        # Unauthenticated MCP request without Bearer token must return 401
        import httpx
        unauth_mcp = httpx.post(
            f"http://127.0.0.1:{port}/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
        assert unauth_mcp.status_code == 401

        toolset = MCPToolset(
            id="test-mcp",
            mcp_server=MCPServerHTTP(
                url=f"http://127.0.0.1:{port}/mcp",
                headers={"Authorization": "Bearer sess-mcp-e2e"},
                allowed_tools=["search_business_facts", "verify_caller", "list_available_slots", "book_appointment"],
                client_session_timeout_seconds=10.0,
            ),
        )
        await toolset.setup()
        tool_names = [t.info.name for t in toolset.tools]
        assert set(tool_names) == {
            "search_business_facts",
            "verify_caller",
            "list_available_slots",
            "book_appointment",
        }

        # Verify caller via live MCP HTTP call using server-scoped Bearer header
        verify_tool = next(t for t in toolset.tools if t.info.name == "verify_caller")
        verify_out = await verify_tool({"phone": "9820555666", "pin": "9999"})
        assert "PAT-103" in str(verify_out)
        await toolset.aclose()
    finally:
        server.should_exit = True
        thread.join(timeout=3)


def test_fastapi_rest_endpoints_and_provider_factory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify REST endpoints, Operator key auth, security headers, CORS, and BYOK providers at 0 tokens."""
    monkeypatch.setenv("VERIDESK_DB_PATH", str(tmp_path / "rest_test.db"))
    monkeypatch.setenv("OPERATOR_KEY", "test-op-secret")
    monkeypatch.setenv("DEEPGRAM_API_KEY", "dg-test")
    monkeypatch.setenv("GOOGLE_API_KEY", "g-test")
    monkeypatch.setenv("SARVAM_API_KEY", "s-test")

    import importlib
    from fastapi.testclient import TestClient
    import backend.main as main_mod
    from agent.providers import build_llm, build_stt, build_tts, build_vad_and_turn_handling

    importlib.reload(main_mod)
    client = TestClient(main_mod.app)

    health_res = client.get("/api/health")
    assert health_res.status_code == 200
    assert health_res.headers.get("x-content-type-options") == "nosniff"
    assert health_res.headers.get("x-frame-options") == "DENY"
    assert "content-security-policy" in health_res.headers

    start_res = client.post("/api/call/start")
    assert start_res.status_code == 200
    assert start_res.json()["session_token"].startswith("sess-")

    # Mutating operator & internal endpoints MUST reject missing or invalid X-Operator-Key
    for path, body in (
        ("/api/chaos", {"force_slot_race": True, "force_timeout_after_commit": False, "operator_offline": True}),
        ("/api/handoff/TCK-NOPE/accept", None),
        ("/api/improvements/analyze", None),
        ("/api/improvements/IMP-NOPE/approve", None),
        ("/api/improvements/IMP-NOPE/rollback", None),
        ("/api/demo/reset", None),
        ("/api/internal/session/s1/event", {"event_type": "ping", "payload": {}, "turn_id": 0}),
        ("/api/internal/session/s1/usage", {"stt_seconds": 1.0}),
    ):
        assert client.post(path, json=body).status_code == 401
        assert client.post(path, json=body, headers={"X-Operator-Key": "wrong-key"}).status_code == 401

    op_headers = {"X-Operator-Key": "test-op-secret"}
    chaos_res = client.post(
        "/api/chaos",
        json={"force_slot_race": True, "force_timeout_after_commit": False, "operator_offline": True},
        headers=op_headers,
    )
    assert chaos_res.status_code == 200
    assert chaos_res.json()["force_slot_race"] is True
    assert chaos_res.json()["operator_offline"] is True

    # Input bounds enforced by Pydantic
    bad_event = client.post(
        "/api/internal/session/s1/event",
        json={"event_type": "", "payload": {}, "turn_id": -1},
        headers=op_headers,
    )
    assert bad_event.status_code == 422

    ov = client.get("/api/overview", headers={"Origin": "http://localhost:5173"})
    assert ov.status_code == 200
    assert ov.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert ov.json()["metrics"]["false_confirmations"] == 0

    blocked_cors = client.get("/api/overview", headers={"Origin": "https://evil.example.com"})
    assert blocked_cors.headers.get("access-control-allow-origin") is None

    assert client.post("/api/demo/reset", headers=op_headers).status_code == 200

    monkeypatch.setenv("PREEMPTIVE_GENERATION", "true")
    for sp in ("deepgram", "sarvam"):
        assert build_stt(sp) is not None
        assert build_tts(sp) is not None
        _, th = build_vad_and_turn_handling(sp)
        assert th["interruption"]["resume_false_interruption"] is True
        assert th["preemptive_generation"]["enabled"] is True
        assert th["preemptive_generation"]["preemptive_tts"] is False
    assert build_llm("google") is not None
    assert build_llm("sarvam") is not None


def test_rate_limiting_and_payload_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify per-IP sliding-window 429 rate limiting and 1 MB max body size guard."""
    import importlib
    from fastapi.testclient import TestClient

    monkeypatch.setenv("VERIDESK_DB_PATH", str(tmp_path / "ratelimit.db"))
    monkeypatch.setenv("VERIDESK_RATE_LIMIT_ENABLED", "1")

    import backend.main as main_mod

    importlib.reload(main_mod)
    main_mod.reset_rate_limiter()
    client = TestClient(main_mod.app)

    # Strict endpoint (/api/call/start): 20 req/min allowed, 21st returns 429 + Retry-After
    for _ in range(20):
        res = client.post("/api/call/start")
        assert res.status_code == 200
    limited = client.post("/api/call/start")
    assert limited.status_code == 429
    assert int(limited.headers.get("retry-after", "0")) >= 1

    # Standard bucket (/api/overview) uses an independent bucket
    ov_res = client.get("/api/overview")
    assert ov_res.status_code == 200

    # Request body exceeding 1 MB must return 413 Payload Too Large
    main_mod.reset_rate_limiter()
    oversized = client.post(
        "/api/chaos",
        content=("x" * (1_048_576 + 128)).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Operator-Key": "veridesk-op-demo"},
    )
    assert oversized.status_code == 413


def test_optional_sarvam_graceful_fallback(monkeypatch: pytest.MonkeyPatch):
    """Verify SPEECH_PROVIDER=sarvam and LLM_PROVIDER=sarvam degrade cleanly if SARVAM_API_KEY is absent."""
    from agent.providers import (
        build_llm,
        build_stt,
        build_tts,
        build_vad_and_turn_handling,
        get_provider_status,
        resolve_effective_providers,
    )

    monkeypatch.setenv("DEEPGRAM_API_KEY", "dg-test")
    monkeypatch.setenv("GOOGLE_API_KEY", "g-test")
    monkeypatch.setenv("SPEECH_PROVIDER", "sarvam")
    monkeypatch.setenv("LLM_PROVIDER", "sarvam")

    for missing_val in ("", "your_sarvam_api_key"):
        if missing_val:
            monkeypatch.setenv("SARVAM_API_KEY", missing_val)
        else:
            monkeypatch.delenv("SARVAM_API_KEY", raising=False)

        eff_speech, eff_llm = resolve_effective_providers()
        assert eff_speech == "deepgram"
        assert eff_llm == "google"
        assert get_provider_status()["sarvam_configured"] is False
        assert type(build_stt()).__name__ == "STT"
        assert type(build_tts()).__name__ in ("TTS", "TTSv2")
        assert type(build_llm()).__name__ == "LLM"
        monkeypatch.setenv("PREEMPTIVE_GENERATION", "true")
        vad_inst, th = build_vad_and_turn_handling()
        assert vad_inst is not None
        assert th["preemptive_generation"]["enabled"] is True


def test_preemptive_generation_defaults_false(monkeypatch: pytest.MonkeyPatch):
    """Verify PREEMPTIVE_GENERATION defaults to False when unset."""
    from agent.providers import build_vad_and_turn_handling

    monkeypatch.delenv("PREEMPTIVE_GENERATION", raising=False)
    for sp in ("deepgram", "sarvam"):
        _, th = build_vad_and_turn_handling(sp)
        assert th["preemptive_generation"]["enabled"] is False
        assert th["preemptive_generation"]["preemptive_tts"] is False


def test_bilingual_gate_prewarm_and_payload_compaction():
    """Verify Hindi/Hinglish Response Verification Gate, prewarm registration, and prompt-cache anchoring."""
    from livekit.agents.llm import FunctionCallOutput
    from agent.worker import prewarm, server

    assert server.setup_fnc is prewarm

    agent = ClinicConcierge()
    agent.reset_for_new_turn()
    agent.caller_language = "hinglish"

    for fake_hi in (
        "Aapka appointment book ho gaya hai.",
        "Slot confirm kar diya hai.",
        "आपका अपॉइंटमेंट बुक हो गया है।",
    ):
        _, allowed, reason = agent.enforce_response_gate(fake_hi)
        assert allowed is False, f"Hinglish/Hindi gate missed: {fake_hi}"
        assert reason == "NO_CURRENT_TURN_DB_RECEIPT"

    # Hinglish confirmation question must be permitted
    _, allowed_q, _ = agent.enforce_response_gate("Kya main Friday 11 AM ka slot confirm karun?")
    assert allowed_q is True

    # Fake Hinglish live transfer while only callback ticket exists
    agent.record_tool_outcome("create_handoff_ticket", json.dumps({"status": "CALLBACK_TICKET"}))
    _, allowed_tr, reason_tr = agent.enforce_response_gate("Maine aapko operator se connect kar diya hai.")
    assert allowed_tr is False
    assert reason_tr == "UNVERIFIED_LIVE_TRANSFER"

    # Verify byte-identical top system prompt, old item pruning, & compaction of bulky tool outputs
    sys_msg = ChatMessage(role="system", content=["STATIC_SYSTEM_PROMPT"])
    bulky_out = FunctionCallOutput(
        call_id="c-old",
        name="list_available_slots",
        output=json.dumps({"exact_match": True, "slots": [{"slot_id": f"S-{i}"} for i in range(12)]}),
        is_error=False,
    )
    ctx = ChatContext(
        items=[
            sys_msg,
            ChatMessage(role="user", content=["ancient 1"]),
            ChatMessage(role="assistant", content=["ancient 2"]),
            ChatMessage(role="user", content=["old q"]),
            bulky_out,
            *[ChatMessage(role="user" if i % 2 == 0 else "assistant", content=[f"turn {i}"]) for i in range(10)],
        ]
    )
    pruned = prune_chat_context(ctx, agent.workflow_state, max_items=12)
    assert pruned.items[0].text_content == "STATIC_SYSTEM_PROMPT"
    assert not any(getattr(x, "text_content", None) == "ancient 1" for x in pruned.items)
    compacted_item = next(x for x in pruned.items if getattr(x, "call_id", None) == "c-old")
    assert len(compacted_item.output) < len(bulky_out.output)
    assert '"pruned": true' in compacted_item.output


def test_env_example_has_placeholders_only():
    """Verify .env.example keeps placeholder values only and .gitignore ignores .env."""
    root = Path(__file__).resolve().parent.parent
    example_txt = (root / ".env.example").read_text(encoding="utf-8")
    for expected_placeholder in (
        "LIVEKIT_URL=wss://your-project.livekit.cloud",
        "LIVEKIT_API_KEY=your_livekit_api_key",
        "LIVEKIT_API_SECRET=your_livekit_api_secret",
        "DEEPGRAM_API_KEY=your_deepgram_api_key",
        "GOOGLE_API_KEY=your_google_ai_studio_api_key",
        "SARVAM_API_KEY=your_sarvam_api_key",
    ):
        assert expected_placeholder in example_txt

    gitignore_txt = (root / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gitignore_txt


def test_phone_first_lookup_new_registration_same_pin_and_reset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify phone-first lookup, collision-free hashed new-patient registration, and Settings PIN reset."""
    monkeypatch.setenv("VERIDESK_DB_PATH", str(tmp_path / "patient_flow.db"))
    import importlib
    from fastapi.testclient import TestClient
    import backend.main as main_mod
    from agent.worker import ALLOWED_MCP_TOOLS

    assert "check_patient_by_phone" in ALLOWED_MCP_TOOLS
    assert "register_patient" in ALLOWED_MCP_TOOLS

    importlib.reload(main_mod)
    client = TestClient(main_mod.app)
    svc = main_mod.clinic
    conn = main_mod.conn

    svc.register_session("sess-new-1", "room-new-1")
    svc.register_session("sess-new-2", "room-new-2")

    # 1. Phone lookup never leaks private details and distinguishes new vs existing
    existing_chk = svc.check_patient_by_phone("+91 98201 11222", session_token="sess-new-1")
    assert existing_chk["exists"] is True
    assert "name" not in existing_chk and "pin" not in existing_chk and "patient_id" not in existing_chk

    new_chk = svc.check_patient_by_phone("9876543210", session_token="sess-new-1")
    assert new_chk["exists"] is False
    assert new_chk["valid_phone"] is True

    # 2. Two distinct callers register cleanly with the exact same 4-digit PIN (hashed independently)
    reg1 = svc.register_patient("sess-new-1", "Riya Deshmukh", "9876543210", "4242")
    reg2 = svc.register_patient("sess-new-2", "Kabir Kulkarni", "9876500000", "4242")
    assert reg1["ok"] is True and reg1["registered"] is True and reg1["verified"] is True
    assert reg2["ok"] is True and reg2["registered"] is True and reg2["verified"] is True
    assert reg1["patient_id"] != reg2["patient_id"]

    row1 = conn.execute("SELECT pin FROM patients WHERE id = ?", (reg1["patient_id"],)).fetchone()
    row2 = conn.execute("SELECT pin FROM patients WHERE id = ?", (reg2["patient_id"],)).fetchone()
    assert row1["pin"].startswith("pbkdf2_sha256$") and row1["pin"] != "4242"
    assert row2["pin"].startswith("pbkdf2_sha256$") and row2["pin"] != row1["pin"]

    # Duplicate phone refuses cleanly without overwriting
    dup = svc.register_patient("sess-new-2", "Other Person", "9876543210", "1111")
    assert dup["ok"] is False and dup["error"] == "PHONE_ALREADY_REGISTERED"

    # Immediate same-call booking succeeds without re-authenticating
    slot = svc.list_available_slots("Mehta")["slots"][0]["slot_id"]
    booked = svc.book_appointment("sess-new-1", slot, confirmed=True, idempotency_key="k-riya-1")
    assert booked["ok"] is True and booked["db_verified"] is True

    # 3. Settings-based PIN reset enforces caller capability / current PIN and never affects other callers
    unauth_reset = client.post("/api/patient/reset-pin", json={"phone": "9876543210", "new_pin": "8765"})
    assert unauth_reset.status_code == 401

    # Leaked/bare session_token without call_secret or current_pin MUST be rejected (P0-1 regression)
    bare_session_reset = client.post(
        "/api/patient/reset-pin",
        json={"session_token": "sess-new-1", "patient_id": reg1["patient_id"], "new_pin": "8765"},
    )
    assert bare_session_reset.status_code == 401

    bad_fmt = client.post("/api/patient/reset-pin", json={"session_token": "sess-new-1", "new_pin": "12"})
    assert bad_fmt.status_code == 422

    call_secret = svc.issue_call_secret("sess-new-1")
    ok_reset = client.post(
        "/api/patient/reset-pin",
        json={
            "session_token": "sess-new-1",
            "call_secret": call_secret,
            "patient_id": reg1["patient_id"],
            "new_pin": "8765",
        },
    )
    assert ok_reset.status_code == 200 and ok_reset.json()["ok"] is True

    updated_hash = conn.execute("SELECT pin FROM patients WHERE id = ?", (reg1["patient_id"],)).fetchone()["pin"]
    assert updated_hash.startswith("pbkdf2_sha256$") and updated_hash != row1["pin"]

    # Old PIN rejected for Riya, new PIN works; Kabir still unaffected with 4242
    svc.register_session("sess-verify-check", "room-v")
    assert svc.verify_caller("sess-verify-check", "9876543210", "4242")["verified"] is False
    assert svc.verify_caller("sess-verify-check", "9876543210", "8765")["verified"] is True
    assert svc.verify_caller("sess-verify-check", "9876500000", "4242")["verified"] is True


def test_three_doctor_roster_and_md_smart_alternatives(clinic_env):
    """Verify 3-doctor setup (2 MD + 1 Specialist), smart cross-MD slot fallback, and prompt onboarding rules."""
    conn, svc, _ = clinic_env
    docs = conn.execute("SELECT id, name, specialty FROM doctors ORDER BY id ASC").fetchall()
    assert len(docs) == 3
    md_docs = [d for d in docs if "MD" in d["specialty"]]
    spec_docs = [d for d in docs if "Specialist" in d["specialty"]]
    assert len(md_docs) == 2
    assert len(spec_docs) == 1

    # Tomorrow 10:00 AM with Dr. Mehta (MD) is pre-booked (APT-1001) -> should return BOTH Dr. Mehta next + Dr. Sharma (MD) 10 AM
    res = svc.list_available_slots("Dr. Mehta", "tomorrow at 10 AM")
    assert res["exact_match"] is False
    alt_doc_ids = {a["doctor_id"] for a in res["alternatives"]}
    assert "DOC-MEHTA" in alt_doc_ids
    assert "DOC-SHARMA" in alt_doc_ids
    assert any(a["doctor_id"] == "DOC-SHARMA" and a["slot_id"].endswith("-1000") for a in res["alternatives"])

    # Verify agent prompt enforces phone-first onboarding, PIN safety reminder, and voice PIN reset redirect
    agent = ClinicConcierge()
    instr = agent.instructions
    assert "check_patient_by_phone" in instr
    assert "register_patient" in instr
    assert "Yeh aapka secret PIN hai" in instr
    assert "Please keep this 4-digit PIN private" in instr
    assert "go to Settings in the app and tap Reset PIN" in instr


def test_specialist_waitlist_and_callback_ticket(clinic_env):
    """When Specialist Dr. Nair's day is full, flag waitlist_eligible and log priority callback ticket cleanly."""
    from datetime import date, timedelta
    from backend.nlu import parse_doctor_id

    conn, svc, _ = clinic_env

    # Dr. Kapoor alias maps to Specialist DOC-NAIR alongside Dr. Priya Nair
    assert parse_doctor_id("Dr. Kapoor") == "DOC-NAIR"

    tomorrow_str = (date.today() + timedelta(days=1)).isoformat()
    initial = svc.list_available_slots("Dr. Kapoor", "tomorrow at 10 AM")
    assert initial["waitlist_eligible"] is False

    # Fill every DOC-NAIR slot on tomorrow's date so zero specialist slots remain open
    conn.execute(
        "UPDATE slots SET status = 'BOOKED' WHERE doctor_id = 'DOC-NAIR' AND SUBSTR(start_iso, 1, 10) = ?",
        (tomorrow_str,),
    )
    conn.commit()

    full_res = svc.list_available_slots("Dr. Nair", "tomorrow at 10 AM")
    assert full_res["exact_match"] is False
    assert not any(
        s["doctor_id"] == "DOC-NAIR" and s["start_iso"][:10] == tomorrow_str
        for s in full_res["slots"]
    )
    assert full_res["waitlist_eligible"] is True
    assert full_res["requested_doctor_id"] == "DOC-NAIR"
    assert full_res["requested_date"] == tomorrow_str

    # Create specialist priority callback / waitlist ticket without altering SQLite schema
    ticket = svc.create_handoff_ticket(
        session_token="sess-aarav",
        reason="Specialist Dr. Priya Nair fully booked on requested date",
        intent="specialist_waitlist",
        summary_points=["Requested specialist consultation for tomorrow morning", "Agreed to priority callback"],
        preferred_doctor="Dr. Priya Nair (Specialist)",
        caller_phone="9820111222",
        preferred_date=tomorrow_str,
    )
    assert ticket["status"] == "CALLBACK_TICKET"
    assert ticket["waitlist_logged"] is True
    assert ticket["ticket_id"].startswith("TCK-")

    row = conn.execute(
        "SELECT intent, summary_json FROM handoff_tickets WHERE id = ?",
        (ticket["ticket_id"],),
    ).fetchone()
    assert row is not None
    assert row["intent"] == "specialist_waitlist"
    payload = json.loads(row["summary_json"])
    assert payload["caller_phone"] == "9820111222"
    assert payload["preferred_date"] == tomorrow_str


@pytest.mark.asyncio
async def test_idle_silence_nudge_and_bilingual_phrases():
    """Verify 15s + 15s idle quota timers, activity reset, and multilingual nudge/disconnect helpers."""
    from agent.concierge import IDLE_NUDGE_FIRST_SECONDS, IDLE_NUDGE_SECOND_SECONDS

    assert IDLE_NUDGE_FIRST_SECONDS == 15.0
    assert IDLE_NUDGE_SECOND_SECONDS == 15.0

    agent = ClinicConcierge()
    assert agent.idle_nudge_stage == 0
    en_nudge = agent.idle_nudge_phrase()
    en_bye = agent.idle_disconnect_phrase()
    assert isinstance(en_nudge, str) and len(en_nudge.strip()) > 10
    assert isinstance(en_bye, str) and len(en_bye.strip()) > 10

    agent.idle_nudge_stage = 1
    agent.note_caller_activity()
    assert agent.idle_nudge_stage == 0

    # Hindi caller turn updates active language & yields valid non-empty localized/bilingual phrases
    turn_hi = ChatContext(items=[ChatMessage(role="system", content=["sys"])])
    await agent.on_user_turn_completed(turn_hi, ChatMessage(role="user", content=["नमस्ते, मुझे कल अपॉइंटमेंट चाहिए"]))
    assert len(agent.idle_nudge_phrase().strip()) > 10
    assert len(agent.idle_disconnect_phrase().strip()) > 10

    # Marathi caller turn yields valid non-empty phrase and preserves safety gates
    turn_mr = ChatContext(items=[ChatMessage(role="system", content=["sys"])])
    await agent.on_user_turn_completed(turn_mr, ChatMessage(role="user", content=["नमस्कार, मला उद्या सकाळी अपॉइंटमेंट हवी आहे"]))
    assert len(agent.idle_nudge_phrase().strip()) > 10
    assert len(agent.idle_disconnect_phrase().strip()) > 10


def test_adaptive_flow_and_safety_gates_preserved():
    """Ensure goal-driven prompt + slang de-escalation keep DB receipt and clinical safety gates intact."""
    agent = ClinicConcierge()
    instr = agent.instructions
    assert "list_available_slots" in instr
    assert "create_handoff_ticket" in instr
    assert "108" in instr or "emergency" in instr.lower()

    agent.reset_for_new_turn()
    _, allowed, reason = agent.enforce_response_gate("Sure, your appointment is confirmed for tomorrow at 10 AM.")
    assert allowed is False
    assert reason == "NO_CURRENT_TURN_DB_RECEIPT"


def test_security_p0_pin_reset_requires_capability_and_scrubs_overview(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """P0-1 regression: leaked active_session_token cannot reset PINs and public overview scrubs phone PII."""
    import importlib
    from fastapi.testclient import TestClient
    import backend.main as main_mod

    monkeypatch.setenv("VERIDESK_DB_PATH", str(tmp_path / "sec_p0.db"))
    monkeypatch.setenv("OPERATOR_KEY", "op-secret-audit")
    importlib.reload(main_mod)
    client = TestClient(main_mod.app)
    svc = main_mod.clinic

    start = client.post("/api/call/start?dry_run=true").json()
    sess_tok = start["session_token"]
    call_secret = start["call_secret"]
    assert call_secret and len(call_secret) >= 20

    # Victim PAT-101 verifies session and triggers waitlist callback containing phone
    assert svc.verify_caller(sess_tok, "9820111222", "1234")["verified"] is True
    svc.create_handoff_ticket(
        session_token=sess_tok,
        reason="Specialist waitlist",
        intent="specialist_waitlist",
        summary_points=["Waitlist requested"],
        preferred_doctor="Dr. Priya Nair (Specialist)",
        caller_phone="9820111222",
    )

    # Public /api/overview must never expose call_secret or full raw caller_phone
    pub_ov = client.get("/api/overview").json()
    assert pub_ov["active_session_token"] == sess_tok
    assert call_secret not in json.dumps(pub_ov)
    assert "9820111222" not in json.dumps(pub_ov)
    assert pub_ov["handoff_tickets"][0]["summary"]["caller_phone_masked"] == "******1222"

    # Authenticated operator receives full callback phone when supplying X-Operator-Key
    op_ov = client.get("/api/overview", headers={"X-Operator-Key": "op-secret-audit"}).json()
    assert op_ov["handoff_tickets"][0]["summary"]["caller_phone"] == "9820111222"

    # Attacker using leaked active_session_token from /api/overview CANNOT reset PAT-101's PIN
    hijack = client.post("/api/patient/reset-pin", json={"session_token": sess_tok, "new_pin": "0000"})
    assert hijack.status_code == 401
    # PAT-101 original PIN still works
    assert svc.verify_caller("sess-check-1", "9820111222", "1234")["verified"] is True

    # Unknown phone vs wrong current_pin return uniform 401 (no phone enumeration oracle)
    unk = client.post(
        "/api/patient/reset-pin",
        json={"phone": "9999988888", "current_pin": "1111", "new_pin": "2222"},
    )
    wrong = client.post(
        "/api/patient/reset-pin",
        json={"phone": "9820111222", "current_pin": "1111", "new_pin": "2222"},
    )
    assert unk.status_code == 401 and wrong.status_code == 401
    assert unk.json()["detail"] == wrong.json()["detail"]

    # Caller with valid phone + current_pin resets cleanly
    cred_reset = client.post(
        "/api/patient/reset-pin",
        json={"phone": "9820111222", "current_pin": "1234", "new_pin": "5555"},
    )
    assert cred_reset.status_code == 200 and cred_reset.json()["ok"] is True

    # Closed session (HANDED_OFF above) rejects call_secret-only reset without current_pin
    closed_reset = client.post(
        "/api/patient/reset-pin",
        json={"session_token": sess_tok, "call_secret": call_secret, "new_pin": "6666"},
    )
    assert closed_reset.status_code == 401


def test_p1_pin_bruteforce_lockout_and_reschedule_integrity_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """P1-1 & P1-4 regression: lock out >5 wrong PIN attempts and catch reschedule IntegrityError safely."""
    import importlib
    from fastapi.testclient import TestClient
    import backend.main as main_mod

    monkeypatch.setenv("VERIDESK_DB_PATH", str(tmp_path / "p1_lock.db"))
    importlib.reload(main_mod)
    client = TestClient(main_mod.app)
    svc = main_mod.clinic

    svc.register_session("sess-bf", "room-bf")
    for _ in range(5):
        r = svc.verify_caller("sess-bf", "9820333444", "0000")
        assert r["verified"] is False and r["error"] == "INVALID_CREDENTIALS"

    # 6th attempt — even with correct PIN — is locked out (anti-brute-force)
    locked = svc.verify_caller("sess-bf", "9820333444", "5678")
    assert locked["verified"] is False and locked["error"] == "PIN_LOCKED"

    # REST reset-pin shares lockout protection and responds HTTP 429
    rest_locked = client.post(
        "/api/patient/reset-pin",
        json={"phone": "9820333444", "current_pin": "5678", "new_pin": "2468"},
    )
    assert rest_locked.status_code == 429

    # Non-locked patient PAT-101 reschedule IntegrityError safety check (simulate conflict on replacement slot)
    assert svc.verify_caller("sess-resch", "9820111222", "1234")["verified"] is True
    taken_slot = main_mod.conn.execute("SELECT slot_id FROM appointments WHERE id = 'APT-1002'").fetchone()["slot_id"]
    conflict_res = svc.reschedule_appointment("sess-resch", "APT-1001", taken_slot, confirmed=True, idempotency_key="k-p1-res")
    assert conflict_res["ok"] is False and conflict_res["error"] == "SLOT_TAKEN"
    assert main_mod.conn.execute("SELECT status FROM appointments WHERE id = 'APT-1001'").fetchone()["status"] == "BOOKED"


def test_p1_concierge_medical_secret_and_marathi_pre_tts_gate():
    """P1-3 regression: Pre-TTS gate blocks unauthorized medical dosages, PBKDF2 hashes, and Marathi false claims."""
    agent = ClinicConcierge()

    agent.reset_for_new_turn()
    _, ok_med, reason_med = agent.enforce_response_gate("You should take Paracetamol 500mg twice daily.")
    assert ok_med is False and reason_med == "CLINICAL_ADVICE_BLOCKED"

    agent.reset_for_new_turn()
    _, ok_sec, reason_sec = agent.enforce_response_gate("Stored hash is pbkdf2_sha256$100000$abcd$1234.")
    assert ok_sec is False and reason_sec == "INTERNAL_SECRET_BLOCKED"

    agent.reset_for_new_turn()
    _, ok_mr, reason_mr = agent.enforce_response_gate("तुमची अपॉइंटमेंट बुक झाले आहे.")
    assert ok_mr is False and reason_mr == "NO_CURRENT_TURN_DB_RECEIPT"


def test_p1_concurrent_sqlite_writes_and_event_logging(clinic_env):
    """P1-2 regression: concurrent reads/writes/log_call_event share sqlite3 connection without lock collisions."""
    from concurrent.futures import ThreadPoolExecutor
    from backend.db import log_call_event

    conn, svc, _ = clinic_env
    svc.verify_caller("sess-aarav", "9820111222", "1234")
    open_slots = svc.list_available_slots("Nair")["slots"]

    def _worker(idx: int) -> None:
        log_call_event(conn, "sess-aarav", "concurrent_ping", {"i": idx}, turn_id=idx)
        _ = svc.list_available_slots("Mehta")
        if idx < len(open_slots):
            svc.book_appointment("sess-aarav", open_slots[idx]["slot_id"], confirmed=True, idempotency_key=f"conc-{idx}")

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(_worker, range(8)))

    cnt = conn.execute("SELECT COUNT(*) FROM call_events WHERE session_token = 'sess-aarav' AND event_type = 'concurrent_ping'").fetchone()[0]
    assert cnt == 8


@pytest.mark.asyncio
async def test_circuit_breaker_stt_tts_llm_fallback_and_safe_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify 60s circuit breaker across STT/TTS/LLM, Groq failover, and 0-token Safe-Mode callback ticket."""
    from livekit.agents import Agent
    from livekit.agents.llm import ChatChunk, ChoiceDelta
    from agent.fallbacks import (
        SAFE_MODE_CALLBACK_SPEECH,
        ProviderCircuitBreaker,
        resolve_llm_chain,
        resolve_stt_chain,
        resolve_tts_chain,
    )
    from agent.providers import get_locked_sarvam_speaker, resolve_effective_providers

    # Verify Sarvam unified voice speaker lock & fallback when SARVAM_API_KEY is present vs absent
    monkeypatch.setenv("SPEECH_PROVIDER", "sarvam")
    monkeypatch.setenv("SARVAM_API_KEY", "sarvam-test-key")
    monkeypatch.setenv("SARVAM_TTS_SPEAKER", "simran_enhi_customer")
    assert get_locked_sarvam_speaker() == "simran_enhi_customer"
    assert resolve_effective_providers()[0] == "sarvam"

    # Simulated clock tests 60s circuit breaker open/half-open/close
    fake_now = [1000.0]
    breaker = ProviderCircuitBreaker(cooldown_seconds=60.0, clock=lambda: fake_now[0])
    assert resolve_stt_chain(breaker, sarvam_ready=True, deepgram_ready=True) == ["sarvam_stt", "deepgram_stt"]
    assert resolve_tts_chain(breaker, sarvam_ready=True, deepgram_ready=True) == ["sarvam_tts", "deepgram_tts"]

    breaker.record_failure("sarvam_stt", status_code=429, error="HTTP 429 rate limit")
    breaker.record_failure("sarvam_tts", status_code=503, error="HTTP 503 unavailable")
    assert breaker.is_open("sarvam_stt") is True
    assert breaker.is_open("sarvam_tts") is True
    assert resolve_stt_chain(breaker, sarvam_ready=True, deepgram_ready=True) == ["deepgram_stt"]
    assert resolve_tts_chain(breaker, sarvam_ready=True, deepgram_ready=True) == ["deepgram_tts"]

    # After 60s cooldown, primary Sarvam closes cleanly
    fake_now[0] += 61.0
    assert breaker.is_open("sarvam_stt") is False
    assert resolve_stt_chain(breaker, sarvam_ready=True, deepgram_ready=True) == ["sarvam_stt", "deepgram_stt"]

    # 3-Tier LLM Fallback: Gemini (429) -> Groq mock stream -> success, then both fail -> Tier 3 Safe-Mode DB ticket
    conn = init_db(db_path=str(tmp_path / "fallback_test.db"), reset=True)
    svc = ClinicService(conn, ChaosState())
    svc.register_session("sess-cb-1", "room-cb")

    telemetry_events: list[tuple[str, dict]] = []

    class _MockGroqLLM:
        def __init__(self, should_fail: bool = False) -> None:
            self.should_fail = should_fail

        async def _gen(self):
            if self.should_fail:
                raise TimeoutError("Groq upstream timed out")
            yield ChatChunk(id="groq-1", delta=ChoiceDelta(role="assistant", content="Groq fallback ready to help."))

        def chat(self, **_kwargs):
            return self._gen()

    async def _failing_primary(*_args, **_kwargs):
        raise RuntimeError("HTTP 429 quota exhausted on Gemini")

    monkeypatch.setattr(Agent.default, "llm_node", _failing_primary)

    llm_breaker = ProviderCircuitBreaker(cooldown_seconds=60.0, clock=lambda: fake_now[0])
    groq_ok = _MockGroqLLM(should_fail=False)
    agent = ClinicConcierge(
        on_telemetry=lambda ev_t, pl, _tid: telemetry_events.append((ev_t, pl)),
        circuit_breaker=llm_breaker,
        primary_llm_name="gemini",
        fallback_llms=[("groq", groq_ok)],
        on_safe_mode_fallback=lambda rsn: svc.create_handoff_ticket(
            session_token="sess-cb-1",
            reason=rsn,
            intent="llm_fallback_callback",
            summary_points=["Safe-Mode fallback triggered"],
            source="LLM_FALLBACK",
        ),
    )

    chat_ctx = ChatContext(
        items=[
            ChatMessage(role="system", content=["sys"]),
            ChatMessage(role="user", content=["Mujhe appointment chahiye"]),
        ]
    )
    chunks_tier2 = [c async for c in agent.llm_node(chat_ctx, [], None)]
    text_tier2 = "".join((c.delta.content or "") for c in chunks_tier2 if getattr(c, "delta", None))
    assert "Groq fallback ready to help" in text_tier2
    assert llm_breaker.is_open("gemini") is True
    assert resolve_llm_chain(llm_breaker, gemini_ready=True, groq_ready=True) == ["groq"]

    # Now make Groq fail too -> Tier 3 Deterministic Safe-Mode (0 tokens) + real SQLite callback ticket
    groq_ok.should_fail = True
    chunks_safe = [c async for c in agent.llm_node(chat_ctx, [], None)]
    text_safe = "".join((c.delta.content or "") for c in chunks_safe if getattr(c, "delta", None))
    assert SAFE_MODE_CALLBACK_SPEECH in text_safe
    assert any(ev == "llm_safe_mode" for ev, _ in telemetry_events)

    cb_rows = conn.execute("SELECT * FROM callback_tickets WHERE session_token = 'sess-cb-1'").fetchall()
    assert len(cb_rows) == 1
    assert cb_rows[0]["source"] == "LLM_FALLBACK"
    assert cb_rows[0]["status"] == "PENDING"
    conn.close()


def test_doctor_admin_auth_dashboard_profile_and_tickets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify Doctor Admin PBKDF2 login, rate limit/lockout, IDOR protection, profile updates, and ticket resolution."""
    import importlib
    from fastapi.testclient import TestClient
    import backend.main as main_mod

    monkeypatch.setenv("VERIDESK_DB_PATH", str(tmp_path / "doc_admin.db"))
    monkeypatch.setenv("DOCTOR_ADMIN_PASSWORD", "DocPass#2026")
    monkeypatch.setenv("VERIDESK_RATE_LIMIT_ENABLED", "0")
    importlib.reload(main_mod)
    client = TestClient(main_mod.app)

    # 1. Public doctor roster returns credentials without password hashes
    pub_res = client.get("/api/doctors/public")
    assert pub_res.status_code == 200
    pub_docs = pub_res.json()["doctors"]
    assert len(pub_docs) == 3
    assert all("admin_password_hash" not in json.dumps(d) for d in pub_docs)
    assert any(d["license_number"] == "MMC-2018-44921" for d in pub_docs)

    stored_hash = main_mod.conn.execute("SELECT admin_password_hash FROM doctors WHERE id = 'DOC-MEHTA'").fetchone()[0]
    assert stored_hash.startswith("pbkdf2_sha256$")

    # 2. Protected routes reject unauthenticated access
    assert client.get("/api/admin/doctor/dashboard").status_code == 401
    assert client.put("/api/admin/doctor/profile", json={"qualification": "MD"}).status_code == 401
    assert client.patch("/api/admin/doctor/tickets/TCK-CB101", json={"status": "RESOLVED"}).status_code == 401

    # 3. Wrong password returns 401; valid password returns 200 + token
    bad_login = client.post("/api/admin/doctor/login", json={"doctor_id": "DOC-MEHTA", "password": "wrong"})
    assert bad_login.status_code == 401

    ok_login = client.post("/api/admin/doctor/login", json={"doctor_id": "DOC-MEHTA", "password": "DocPass#2026"})
    assert ok_login.status_code == 200
    mehta_token = ok_login.json()["token"]
    assert mehta_token.startswith("doc_")

    # 4. Dashboard scopes strictly to DOC-MEHTA (bookings + callback_tickets)
    dash = client.get("/api/admin/doctor/dashboard", headers={"X-Doctor-Token": mehta_token})
    assert dash.status_code == 200
    dash_json = dash.json()
    assert dash_json["doctor"]["id"] == "DOC-MEHTA"
    assert any(b["id"] == "APT-1001" for b in dash_json["bookings"])
    assert not any(b["id"] == "APT-1002" for b in dash_json["bookings"])
    assert any(t["ticket_id"] == "TCK-CB101" and t["status"] == "PENDING" for t in dash_json["callback_tickets"])
    assert not any(t["ticket_id"] == "TCK-CB102" for t in dash_json["callback_tickets"])

    # 5. IDOR prevention: DOC-SHARMA cannot resolve DOC-MEHTA's ticket TCK-CB101
    sharma_login = client.post("/api/admin/doctor/login", json={"doctor_id": "DOC-SHARMA", "password": "DocPass#2026"})
    sharma_token = sharma_login.json()["token"]
    cross_patch = client.patch(
        "/api/admin/doctor/tickets/TCK-CB101",
        json={"status": "RESOLVED"},
        headers={"X-Doctor-Token": sharma_token},
    )
    assert cross_patch.status_code == 403

    # DOC-MEHTA resolves TCK-CB101 -> persists as RESOLVED
    res_patch = client.patch(
        "/api/admin/doctor/tickets/TCK-CB101",
        json={"status": "RESOLVED"},
        headers={"X-Doctor-Token": mehta_token},
    )
    assert res_patch.status_code == 200
    assert res_patch.json()["ticket"]["status"] == "RESOLVED"
    resolved_only = client.get(
        "/api/admin/doctor/dashboard?ticket_status=RESOLVED",
        headers={"X-Doctor-Token": mehta_token},
    ).json()["callback_tickets"]
    assert any(t["ticket_id"] == "TCK-CB101" for t in resolved_only)

    # 6. Profile & schedule update persists in SQLite and appears in public roster
    open_slot = next(s["slot_id"] for s in dash_json["slots"] if s["status"] == "OPEN")
    prof_res = client.put(
        "/api/admin/doctor/profile",
        headers={"X-Doctor-Token": mehta_token},
        json={
            "qualification": "MBBS, MD (Family & General Medicine)",
            "license_number": "MMC-2018-44921",
            "license_valid_until": "2031-06-30",
            "bio_short": "Updated primary care & preventive medicine.",
            "fee_inr": 550,
            "slot_updates": [{"slot_id": open_slot, "status": "BLOCKED"}],
        },
    )
    assert prof_res.status_code == 200
    updated_pub = next(d for d in client.get("/api/doctors/public").json()["doctors"] if d["id"] == "DOC-MEHTA")
    assert updated_pub["license_valid_until"] == "2031-06-30"
    assert updated_pub["fee_inr"] == 550
    assert main_mod.conn.execute("SELECT status FROM slots WHERE id = ?", (open_slot,)).fetchone()["status"] == "BLOCKED"

    # 7. Brute-force protection returns HTTP 429 after 5 failed attempts
    for _ in range(5):
        client.post("/api/admin/doctor/login", json={"doctor_id": "DOC-NAIR", "password": "bad"})
    locked_res = client.post("/api/admin/doctor/login", json={"doctor_id": "DOC-NAIR", "password": "DocPass#2026"})
    assert locked_res.status_code == 429
    assert int(locked_res.headers.get("retry-after", "0")) >= 1


def test_doctor_cards_telemetry_and_session_input_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify doctor_cards telemetry trigger and call_secret-protected POST /api/session/{token}/input."""
    import importlib
    from fastapi.testclient import TestClient
    import backend.main as main_mod

    monkeypatch.setenv("VERIDESK_DB_PATH", str(tmp_path / "cards_test.db"))
    importlib.reload(main_mod)
    client = TestClient(main_mod.app)

    emitted: list[tuple[str, dict]] = []
    agent = ClinicConcierge(on_telemetry=lambda ev_t, pl, _t: emitted.append((ev_t, pl)))
    agent.reset_for_new_turn()
    agent.maybe_emit_doctor_cards_for_speech("Which doctor would you like to consult today?")
    assert any(ev == "doctor_cards" for ev, _ in emitted)

    start = client.post("/api/call/start?dry_run=true").json()
    sess_tok = start["session_token"]
    secret = start["call_secret"]

    assert client.post(f"/api/session/{sess_tok}/input", json={"text": "Select Dr. Mehta"}).status_code == 401
    ok = client.post(
        f"/api/session/{sess_tok}/input",
        json={
            "text": "I'd like to select Dr. Ananya Mehta (MD).",
            "doctor_id": "DOC-MEHTA",
            "doctor_name": "Dr. Ananya Mehta (MD)",
            "call_secret": secret,
        },
    )
    assert ok.status_code == 200
    evs = client.get(f"/api/session/{sess_tok}").json()["events"]
    assert any(e["event_type"] == "doctor_selected" and e["payload"]["doctor_id"] == "DOC-MEHTA" for e in evs)


def test_ticket_status_standardization_migration_and_analyzer_compat(tmp_path: Path):
    """Verify idempotent startup migration of legacy CALLBACK TICKET/ACCEPTED rows & analyzer compatibility."""
    import sqlite3
    from backend.db import init_db, normalize_ticket_status
    from backend.analyzer import generate_improvement_proposals, summarize_ticket_counts

    assert normalize_ticket_status("PENDING") == "PENDING"
    assert normalize_ticket_status("RESOLVED") == "RESOLVED"
    assert normalize_ticket_status("CALLBACK TICKET") == "PENDING"
    assert normalize_ticket_status("CALLBACK_TICKET") == "PENDING"
    assert normalize_ticket_status("ACCEPTED") == "PENDING"

    db_path = str(tmp_path / "legacy_tickets.db")
    conn = init_db(db_path=db_path, reset=True)
    # Seed a legacy ACCEPTED handoff ticket and unresolved callback ticket directly cleanly
    conn.execute("INSERT OR IGNORE INTO call_sessions (session_token, room_name, created_at) VALUES ('s-leg', 'r-leg', '2026-12-01T10:00:00+05:30')")
    conn.execute(
        """
        INSERT INTO handoff_tickets (id, session_token, patient_id, patient_verified, intent, reason, summary_json, status, created_at)
        VALUES ('TCK-LEG1', 's-leg', 'PAT-101', 1, 'referral', 'Legacy accepted ticket', '{}', 'ACCEPTED', '2026-12-01T10:01:00+05:30')
        """
    )
    conn.execute(
        """
        INSERT INTO callback_tickets (ticket_id, session_token, patient_id, patient_phone, patient_name, doctor_id, reason, status, source, created_at)
        VALUES ('TCK-RES1', 's-leg', 'PAT-101', '9820111222', 'Aarav', 'DOC-MEHTA', 'Done ticket', 'RESOLVED', 'WAITLIST', '2026-12-01T10:02:00+05:30')
        """
    )
    conn.close()

    # Also verify old DB without CHECK constraint containing 'CALLBACK TICKET' migrates cleanly on init_db(reset=False)
    raw = sqlite3.connect(db_path)
    raw.execute("DROP TABLE callback_tickets;")
    raw.execute(
        """
        CREATE TABLE callback_tickets (
            ticket_id TEXT PRIMARY KEY,
            session_token TEXT NOT NULL,
            patient_id TEXT,
            patient_phone TEXT NOT NULL DEFAULT '',
            patient_name TEXT NOT NULL DEFAULT 'Caller',
            doctor_id TEXT NOT NULL DEFAULT 'DOC-MEHTA',
            reason TEXT NOT NULL,
            status TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'ESCALATION',
            resolved_by TEXT,
            resolved_at TEXT,
            created_at TEXT NOT NULL
        );
        """
    )
    raw.execute(
        """
        INSERT INTO callback_tickets (ticket_id, session_token, doctor_id, reason, status, source, created_at)
        VALUES ('TCK-SPACE1', 's-leg', 'DOC-MEHTA', 'Legacy space status', 'CALLBACK TICKET', 'ESCALATION', '2026-12-01T10:05:00+05:30')
        """
    )
    raw.execute(
        """
        INSERT INTO callback_tickets (ticket_id, session_token, doctor_id, reason, status, source, created_at)
        VALUES ('TCK-ACC1', 's-leg', 'DOC-MEHTA', 'Legacy accepted status', 'ACCEPTED', 'WAITLIST', '2026-12-01T10:06:00+05:30')
        """
    )
    raw.commit()
    raw.close()

    migrated = init_db(db_path=db_path, reset=False)
    for tid in ("TCK-SPACE1", "TCK-ACC1"):
        row = migrated.execute("SELECT status FROM callback_tickets WHERE ticket_id = ?", (tid,)).fetchone()
        assert row is not None and row["status"] == "PENDING"
    leg_row = migrated.execute("SELECT status FROM handoff_tickets WHERE id = 'TCK-LEG1'").fetchone()
    assert leg_row is not None and leg_row["status"] == "PENDING"

    counts = summarize_ticket_counts(migrated)
    assert counts["pending"] >= 2 and counts["total"] >= 2

    proposals = generate_improvement_proposals(migrated)
    assert any(p["target_id"] == "POLICY-HINGLISH-CONFIRM" for p in proposals)
    migrated.close()


@pytest.mark.asyncio
async def test_multilingual_detection_and_streaming_transcript_telemetry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify en/hi/hinglish/mr detection, language_detected telemetry & segment_id streaming persistence."""
    import importlib
    from fastapi.testclient import TestClient
    import backend.main as main_mod
    from backend.nlu import detect_language

    assert detect_language("Book an appointment with Dr. Mehta tomorrow at 10 AM") == "en"
    assert detect_language("Kal subah 10 baje Dr. Mehta ka slot book karna hai") == "hinglish"
    assert detect_language("मुझे कल सुबह 10 बजे डॉक्टर मेहता के साथ अपॉइंटमेंट चाहिए") == "hi"
    assert detect_language("मला उद्या सकाळी १० वाजता डॉक्टर मेहता यांची अपॉइंटमेंट हवी आहे") == "mr"
    assert detect_language("mala udya sakali appointment pahije") == "mr"
    assert detect_language("appointment", stt_lang="mr-IN") == "mr"

    emitted: list[tuple[str, dict, int]] = []
    agent = ClinicConcierge(on_telemetry=lambda ev_type, payload, tid: emitted.append((ev_type, payload, tid)))
    await agent.on_user_turn_completed(
        ChatContext(items=[ChatMessage(role="system", content=["sys"])]),
        ChatMessage(role="user", content=["मला उद्या सकाळी अपॉइंटमेंट हवी आहे"]),
    )
    assert agent.caller_language == "mr"
    assert any(ev == "language_detected" and p.get("language") == "mr" for ev, p, _ in emitted)
    assert "आहात" in agent.idle_nudge_phrase()
    assert "व्यस्त" in agent.idle_disconnect_phrase()

    monkeypatch.setenv("VERIDESK_DB_PATH", str(tmp_path / "lang_stream_test.db"))
    monkeypatch.setenv("OPERATOR_KEY", "test-op-secret")
    importlib.reload(main_mod)
    client = TestClient(main_mod.app)

    start = client.post("/api/call/start?dry_run=true").json()
    sess_tok = start["session_token"]
    headers = {"X-Operator-Key": "test-op-secret"}

    lang_ev = client.post(
        f"/api/internal/session/{sess_tok}/event",
        headers=headers,
        json={"event_type": "language_detected", "payload": {"language": "mr", "source": "stt"}, "turn_id": 1},
    )
    assert lang_ev.status_code == 200

    p1 = client.post(
        f"/api/internal/session/{sess_tok}/event",
        headers=headers,
        json={
            "event_type": "transcript",
            "payload": {"role": "user", "text": "मला उद्या", "segment_id": "seg-mr-1", "final": False, "language": "mr"},
            "turn_id": 1,
        },
    )
    p2 = client.post(
        f"/api/internal/session/{sess_tok}/event",
        headers=headers,
        json={
            "event_type": "transcript",
            "payload": {
                "role": "user",
                "text": "मला उद्या सकाळी डॉक्टर मेहता हवे आहेत.",
                "segment_id": "seg-mr-1",
                "final": True,
                "language": "mr",
            },
            "turn_id": 1,
        },
    )
    assert p1.status_code == 200 and p2.status_code == 200

    evs = client.get(f"/api/session/{sess_tok}").json()["events"]
    assert any(e["event_type"] == "language_detected" and e["payload"]["language"] == "mr" for e in evs)
    seg_evs = [e for e in evs if e["event_type"] == "transcript" and e["payload"].get("segment_id") == "seg-mr-1"]
    assert len(seg_evs) == 2
    assert seg_evs[0]["payload"]["final"] is False and seg_evs[0]["payload"]["language"] == "mr"
    assert seg_evs[1]["payload"]["final"] is True and seg_evs[1]["payload"]["language"] == "mr"


def test_audit_remediations_csp_sanitized_500_marathi_gate_and_session_pruning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Verify P1/P2 audit fixes: Google Fonts CSP, sanitized 500 JSON, Marathi Pre-TTS gate, and expired doctor token pruning."""
    import importlib
    import time as pytime
    from fastapi.testclient import TestClient
    import backend.main as main_mod
    from agent.concierge import ClinicConcierge

    # 1. CSP allows Google Fonts CSS + woff2 on FastAPI production build without breaking script-src 'self'
    monkeypatch.setenv("VERIDESK_DB_PATH", str(tmp_path / "audit_fix.db"))
    importlib.reload(main_mod)
    test_client = TestClient(main_mod.app, raise_server_exceptions=False)
    health_res = test_client.get("/api/health")
    assert health_res.status_code == 200
    csp = health_res.headers.get("content-security-policy", "")
    assert "https://fonts.googleapis.com" in csp
    assert "https://fonts.gstatic.com" in csp
    assert "script-src 'self'" in csp

    # 2. Sanitized unhandled 500 handler never leaks tracebacks
    @main_mod.app.get("/api/_test_boom")
    def _boom_route():
        raise RuntimeError("secret_internal_db_stack_marker")

    boom_res = test_client.get("/api/_test_boom")
    assert boom_res.status_code == 500
    assert "secret_internal_db_stack_marker" not in boom_res.text
    assert boom_res.json().get("detail")

    # 3. Marathi Pre-TTS gate returns localized Marathi safety & verification strings
    agent = ClinicConcierge()
    agent.caller_language = "mr"
    agent.reset_for_new_turn()
    msg_unver, allowed_unver, reason_unver = agent.enforce_response_gate("तुमची अपॉइंटमेंट बुक झाले आहे.")
    assert allowed_unver is False and reason_unver == "NO_CURRENT_TURN_DB_RECEIPT"
    assert "डेटाबेस" in msg_unver
    msg_med, allowed_med, reason_med = agent.enforce_response_gate("You should take Paracetamol 500mg twice daily.")
    assert allowed_med is False and reason_med == "CLINICAL_ADVICE_BLOCKED"
    assert "१०८" in msg_med

    # 4. Expired doctor admin session tokens are lazily evicted on login when >= 64 sessions exist
    svc = main_mod.clinic
    past = pytime.monotonic() - 10.0
    for i in range(65):
        svc._doctor_sessions[f"doc_expired_{i}"] = ("DOC-MEHTA", past)
    login_res = svc.login_doctor("DOC-MEHTA", "ApexDoc#2026", client_ip="127.0.0.99")
    assert login_res["ok"] is True
    assert not any(k.startswith("doc_expired_") for k in svc._doctor_sessions)


@pytest.mark.asyncio
async def test_agent_call_hold_pauses_idle_and_suppresses_tts():
    """Verify call hold pauses inactivity timer, blocks slow fallback speech, and drops outgoing TTS frames."""
    from livekit.agents.voice.agent import ModelSettings

    agent = ClinicConcierge()
    assert agent.on_hold is False

    agent.idle_nudge_stage = 1
    agent.set_hold(True)
    assert agent.on_hold is True
    assert agent.speak_slow_fallback_once() is False

    async def _sample_text():
        yield "Hello caller, please confirm."

    frames = []
    async for frame in agent.tts_node(_sample_text(), ModelSettings()):
        frames.append(frame)
    assert frames == []

    agent.idle_nudge_stage = 1
    agent.set_hold(False)
    assert agent.on_hold is False
    assert agent.idle_nudge_stage == 0


def test_self_improvement_validation_safety_and_livekit_cost_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify safe pre-apply draft validation, error-event clustering, task completion rate, and LiveKit cost breakdown."""
    import importlib
    from fastapi.testclient import TestClient
    from agent.worker import _estimate_cost_breakdown

    breakdown = _estimate_cost_breakdown(
        speech_provider="sarvam",
        llm_provider="google",
        stt_seconds=90.0,
        tts_chars=500,
        in_tok=2000,
        cached_tok=1500,
        out_tok=250,
        call_duration_seconds=120.0,
    )
    assert breakdown["stt_cost_usd"] > 0
    assert breakdown["tts_cost_usd"] > 0
    assert breakdown["llm_cost_usd"] > 0
    assert breakdown["livekit_cost_usd"] > 0
    assert breakdown["total_cost_usd"] == round(
        breakdown["stt_cost_usd"]
        + breakdown["tts_cost_usd"]
        + breakdown["llm_cost_usd"]
        + breakdown["livekit_cost_usd"],
        6,
    )

    monkeypatch.setenv("VERIDESK_DB_PATH", str(tmp_path / "imp_val.db"))
    monkeypatch.setenv("OPERATOR_KEY", "test-op-key")
    import backend.main as bm

    importlib.reload(bm)
    client = TestClient(bm.app)
    op_hdr = {"X-Operator-Key": "test-op-key"}
    try:
        bm.clinic.register_session("sess-imp", "room-imp")
        bm.clinic.search_business_facts("Is wheelchair ramp access available?", session_token="sess-imp")
        bm.log_call_event(bm.conn, "sess-imp", "timeout_unknown", {"slot_id": "SLT-1"}, turn_id=2)
        client.post(
            "/api/internal/session/sess-imp/usage",
            headers=op_hdr,
            json={
                "stt_seconds": 60.0,
                "tts_chars": 300,
                "llm_input_tokens": 1000,
                "llm_cached_tokens": 700,
                "llm_output_tokens": 120,
                "total_cost_usd": breakdown["total_cost_usd"],
                "p50_latency_ms": 420.0,
                "p95_latency_ms": 680.0,
                "resolved": 1,
                "resolution_type": "AUTO_RESOLVED",
                "status": "RESOLVED",
            },
        )

        # Operator auth required for analyze/validate/approve/rollback
        assert client.post("/api/improvements/analyze").status_code == 401
        an_res = client.post("/api/improvements/analyze", headers=op_hdr)
        assert an_res.status_code == 200
        proposals = an_res.json()["proposals"]
        assert len(proposals) >= 2
        kb_prop = next(p for p in proposals if p["target_id"] == "KB-ACCESSIBILITY")
        assert kb_prop["validation"]["valid"] is True

        val_res = client.post(f"/api/improvements/{kb_prop['id']}/validate", headers=op_hdr)
        assert val_res.status_code == 200
        assert val_res.json()["valid"] is True
        assert "clinical_safety_guard" in val_res.json()["checks"]

        # Unsafe draft must be blocked cleanly by validate + approve
        unsafe_json = '{"action":"upsert_kb_fact","source_id":"KB-UNSAFE","category":"policy","title":"Unsafe","after":"We prescribe 500mg antibiotic dosage directly."}'
        bm.conn.execute(
            """
            INSERT INTO improvement_proposals
            (id, created_at, cluster_theme, evidence_sessions_json, target_type, target_id,
             proposed_diff_json, generated_test_json, baseline_score, candidate_score, status, previous_snapshot_json)
            VALUES ('IMP-BAD', '2026-12-05T00:00:00+05:30', 'Unsafe test', '[]', 'kb_fact', 'KB-UNSAFE', ?, ?, 0.5, 0.9, 'DRAFT', '{}')
            """,
            (unsafe_json, '{"id":"REG-BAD","scenario":"test","expected_source_id":"KB-UNSAFE"}'),
        )
        bm.conn.commit()
        assert client.post("/api/improvements/IMP-BAD/validate", headers=op_hdr).json()["valid"] is False
        assert client.post("/api/improvements/IMP-BAD/approve", headers=op_hdr).status_code == 400

        # Valid draft approves cleanly + overview exposes completion rate and cost model
        assert client.post(f"/api/improvements/{kb_prop['id']}/approve", headers=op_hdr).status_code == 200
        ov = client.get("/api/overview").json()
        assert ov["metrics"]["task_completion_rate_pct"] == 100.0
        assert "LiveKit" in ov["metrics"]["cost_model"]

        assert client.post(f"/api/improvements/{kb_prop['id']}/rollback", headers=op_hdr).status_code == 200
    finally:
        bm.conn.close()


def test_demo_reset_in_place_concurrency_and_state_clear(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify POST /api/demo/reset resets in place on the shared WAL conn without closing live handles."""
    import importlib
    from concurrent.futures import ThreadPoolExecutor
    from fastapi.testclient import TestClient

    monkeypatch.setenv("VERIDESK_DB_PATH", str(tmp_path / "reset_conc.db"))
    monkeypatch.setenv("OPERATOR_KEY", "test-op-key")
    monkeypatch.setenv("DOCTOR_ADMIN_PASSWORD", "test-doc-pw")
    import backend.main as bm

    importlib.reload(bm)
    client = TestClient(bm.app)
    op_hdr = {"X-Operator-Key": "test-op-key"}
    try:
        login = client.post("/api/admin/doctor/login", json={"doctor_id": "DOC-MEHTA", "password": "test-doc-pw"})
        assert login.status_code == 200
        tok = login.json()["token"]
        initial_conn = bm.conn

        def _worker(i: int) -> int:
            if i % 3 == 0:
                return client.post("/api/demo/reset", headers=op_hdr).status_code
            r = client.post(
                f"/api/internal/session/sess-conc-{i}/event",
                headers=op_hdr,
                json={"event_type": "transcript", "payload": {"role": "user", "text": f"hi {i}"}, "turn_id": 1},
            )
            return r.status_code

        with ThreadPoolExecutor(max_workers=6) as pool:
            codes = list(pool.map(_worker, range(18)))
        assert all(c == 200 for c in codes)
        assert bm.conn is initial_conn
        assert client.get("/api/admin/doctor/dashboard", headers={"X-Doctor-Token": tok}).status_code == 401
    finally:
        bm.conn.close()


def test_deepgram_ttsv2_flux_marathi_routing_stt_hints_and_aura_fallback(monkeypatch: pytest.MonkeyPatch):
    """Verify Deepgram TTSv2 flux-anjali-hi upgrade, Marathi routing, STT multi hints, and aura-2 fallback."""
    from livekit.plugins import deepgram
    from agent.concierge import ClinicConcierge
    from agent.providers import build_stt, build_tts, resolve_deepgram_tts_model

    monkeypatch.setenv("DEEPGRAM_API_KEY", "dg-test")
    monkeypatch.setenv("DEEPGRAM_TTS_MODEL", "aura-2-andromeda-en")
    monkeypatch.delenv("DEEPGRAM_MARATHI_TTS_MODEL", raising=False)

    assert resolve_deepgram_tts_model("en") == "flux-anjali-hi"
    assert resolve_deepgram_tts_model("mr") == "flux-anjali-hi"
    tts_inst = build_tts("deepgram")
    assert type(tts_inst).__name__ == "TTSv2"
    assert tts_inst.model == "flux-anjali-hi"

    monkeypatch.setenv("DEEPGRAM_MARATHI_TTS_MODEL", "flux-custom-mr")
    assert resolve_deepgram_tts_model("mr") == "flux-custom-mr"
    assert build_tts("deepgram", language="mr").model == "flux-custom-mr"

    stt_inst = build_stt("deepgram")
    assert stt_inst._opts.language == "multi"
    assert getattr(stt_inst._opts, "language_hint", None) == ["en", "hi", "mr"]
    assert getattr(stt_inst._opts, "endpointing_ms", None) == 250

    # Graceful fallback to aura-2 when TTSv2 raises
    def _boom(*_a, **_kw):
        raise RuntimeError("TTSv2 init failed")

    monkeypatch.setattr(deepgram, "TTSv2", _boom)
    fallback_tts = build_tts("deepgram")
    assert type(fallback_tts).__name__ == "TTS"
    assert fallback_tts.model == "aura-2-andromeda-en"

    # Concierge Marathi spoken numbers/dates prompt rule + Devanagari Hindi + STT disambiguation + speech normalization
    from agent.concierge import normalize_text_for_speech

    agent = ClinicConcierge(tools=[])
    assert "Marathi Spoken Clarity" in agent.instructions
    assert "पाचशे रुपये" in agent.instructions
    assert "consultation fee is 500 rupees" in agent.instructions
    assert "Devanagari" in agent.instructions
    assert "fetch" in agent.instructions

    assert normalize_text_for_speech("Dr. Ananya Mehta (MD) (fees Rs. 500) — ya Dr. Priya Nair (Specialist)") == (
        "Doctor Ananya Mehta, consultation fee 500 rupees, ya Doctor Priya Nair, Specialist"
    )
    assert normalize_text_for_speech("डॉ. मेहता ₹500", caller_language="hi") == "डॉ. मेहता 500 रुपये"
    assert normalize_text_for_speech("Dr. Rohan Sharma ₹600", caller_language="mr") == "Doctor Rohan Sharma 600 रुपये"
    assert normalize_text_for_speech("Hello, welcome to A P E X Care Clinic.", tts_model="flux-anjali-hi") == (
        "Hello, welcome to एपेक्स Care Clinic."
    )
    assert normalize_text_for_speech("Welcome to APEX Care Clinic.", caller_language="en") == (
        "Welcome to apex Care Clinic."
    )
    assert normalize_text_for_speech("Aapka swagat hai, हााई, appointment book karna hai", caller_language="hinglish") == (
        "Aapka swagat है, है, appointment book karna है"
    )


def test_strict_patient_data_isolation_and_appointment_dates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify strict API/DB-level patient data isolation and full date/time metadata with 0 external tokens."""
    import importlib
    from fastapi.testclient import TestClient
    import backend.main as bm

    monkeypatch.setenv("VERIDESK_DB_PATH", str(tmp_path / "isolation_test.db"))
    monkeypatch.setenv("OPERATOR_KEY", "test-op-isolation")
    importlib.reload(bm)
    client = TestClient(bm.app)
    svc = bm.clinic

    try:
        # 1. Public / unverified /api/overview exposes 0 patient appointments while returning public doctors
        #    and zero fake/dummy telemetry when 0 calls have occurred yet.
        pub_ov = client.get("/api/overview")
        assert pub_ov.status_code == 200
        pub_data = pub_ov.json()
        assert pub_data["appointments"] == []
        assert len(pub_data["doctors"]) == 3
        assert pub_data["metrics"]["total_calls"] == 0
        assert pub_data["metrics"]["resolved_calls"] == 0
        assert pub_data["metrics"]["total_cost_usd"] == 0.0
        assert pub_data["metrics"]["cost_per_resolved_call_usd"] is None
        assert pub_data["metrics"]["p50_latency_ms"] is None
        assert pub_data["metrics"]["p95_latency_ms"] is None
        assert pub_data["metrics"]["latest_waterfall"] is None
        assert pub_data["metrics"]["task_completion_rate_pct"] is None
        assert client.get("/api/appointments").status_code == 401

        # 2. Live call sessions (dry_run=False) stay private & unverified returns [] appointments
        call_a = client.post("/api/call/start").json()
        sess_a = call_a["session_token"]
        sec_a = call_a["call_secret"]
        hdr_a = {"X-Call-Secret": sec_a}

        pub_after_start = client.get("/api/overview").json()
        assert pub_after_start["appointments"] == []
        assert pub_after_start["active_session_token"] != sess_a

        # Before verifying identity, caller has 0 appointments and /api/appointments rejects 401
        pre_ver_ov = client.get("/api/overview", params={"session_token": sess_a}, headers=hdr_a).json()
        assert pre_ver_ov["appointments"] == []
        assert client.get("/api/appointments", params={"session_token": sess_a}, headers=hdr_a).status_code == 401

        # 3. Verify Patient A (PAT-101 Aarav Kulkarni) -> strictly isolated + IDOR blocked without secret
        assert svc.verify_caller(sess_a, "9820111222", "1234")["verified"] is True

        # Unauthorized device knowing sess_a without X-Call-Secret gets 0 appointments / 401
        assert client.get(f"/api/session/{sess_a}").status_code == 401
        assert client.get("/api/appointments", params={"session_token": sess_a}).status_code == 401
        assert client.get("/api/overview", params={"session_token": sess_a}).json()["appointments"] == []

        # Authorized Patient A sees ONLY PAT-101 bookings (never PAT-102 / APT-1002) with date & time intact
        ov_a = client.get("/api/overview", params={"session_token": sess_a}, headers=hdr_a).json()
        appts_a_res = client.get("/api/appointments", params={"session_token": sess_a}, headers=hdr_a)
        assert appts_a_res.status_code == 200
        appts_a = appts_a_res.json()["appointments"]
        assert appts_a == ov_a["appointments"]
        assert len(appts_a) >= 1
        assert all(a["patient_id"] == "PAT-101" for a in appts_a)
        assert any(a["id"] == "APT-1001" for a in appts_a)
        assert not any(a["id"] == "APT-1002" or a["patient_id"] == "PAT-102" for a in appts_a)
        for a in appts_a:
            assert isinstance(a["date_label"], str) and len(a["date_label"]) > 0
            assert isinstance(a["time_label"], str) and len(a["time_label"]) > 0
            assert isinstance(a["start_iso"], str) and len(a["start_iso"]) >= 10
            assert isinstance(a["created_at"], str) and len(a["created_at"]) >= 10

        # Also verify Patient B (PAT-102 Sneha Patil) on a second session never sees PAT-101 bookings
        call_b = client.post("/api/call/start").json()
        sess_b = call_b["session_token"]
        hdr_b = {"X-Call-Secret": call_b["call_secret"]}
        assert svc.verify_caller(sess_b, "9820333444", "5678")["verified"] is True
        appts_b = client.get("/api/appointments", params={"session_token": sess_b}, headers=hdr_b).json()["appointments"]
        assert len(appts_b) == 1
        assert appts_b[0]["id"] == "APT-1002"
        assert appts_b[0]["patient_id"] == "PAT-102"
        assert not any(a["patient_id"] == "PAT-101" for a in appts_b)

        # Cross-session capability check: Patient A's secret cannot read Patient B's scoped records
        assert client.get("/api/appointments", params={"session_token": sess_b}, headers=hdr_a).status_code == 401

        # 4. Newly registered Patient C naturally gets [] until they book, then sees ONLY their own booking
        call_c = client.post("/api/call/start").json()
        sess_c = call_c["session_token"]
        hdr_c = {"X-Call-Secret": call_c["call_secret"]}
        reg_c = svc.register_patient(sess_c, "Meera Deshmukh", "9876543219", "2468")
        assert reg_c["verified"] is True
        pid_c = reg_c["patient_id"]
        assert client.get("/api/appointments", params={"session_token": sess_c}, headers=hdr_c).json()["appointments"] == []

        slot_c = svc.list_available_slots("Mehta")["slots"][0]["slot_id"]
        booked_c = svc.book_appointment(sess_c, slot_c, confirmed=True, idempotency_key="iso-book-c")
        assert booked_c["ok"] is True and booked_c["db_verified"] is True
        appts_c = client.get("/api/appointments", params={"session_token": sess_c}, headers=hdr_c).json()["appointments"]
        assert len(appts_c) == 1
        assert appts_c[0]["patient_id"] == pid_c
        assert appts_c[0]["id"] == booked_c["booking_id"]
        assert appts_c[0]["start_iso"] and appts_c[0]["created_at"]

        # 5. Live incremental usage telemetry (final=False) updates real measured usage/cost while keeping ACTIVE
        op_hdr = {"X-Operator-Key": "test-op-isolation"}
        inc_res = client.post(
            f"/api/internal/session/{sess_c}/usage",
            headers=op_hdr,
            json={
                "stt_seconds": 12.5,
                "tts_chars": 240,
                "llm_input_tokens": 900,
                "llm_cached_tokens": 600,
                "llm_output_tokens": 110,
                "total_cost_usd": 0.00895,
                "p50_latency_ms": 510.0,
                "p95_latency_ms": 510.0,
                "resolved": 1,
                "resolution_type": "AUTO_RESOLVED",
                "status": "ACTIVE",
                "final": False,
            },
        )
        assert inc_res.status_code == 200
        sess_mid = client.get(f"/api/session/{sess_c}", headers=hdr_c).json()["session"]
        assert sess_mid["status"] == "ACTIVE"
        assert sess_mid["ended_at"] is None
        assert sess_mid["total_cost_usd"] == pytest.approx(0.00895)
        ov_mid = client.get("/api/overview", params={"session_token": sess_c}, headers=hdr_c).json()["metrics"]
        assert ov_mid["total_cost_usd"] == pytest.approx(0.00895)
        assert ov_mid["p50_latency_ms"] == 510.0
        assert ov_mid["p95_latency_ms"] == 510.0
    finally:
        bm.conn.close()


@pytest.mark.asyncio
async def test_delayed_welcome_greeting_and_bare_hello_handling(monkeypatch: pytest.MonkeyPatch):
    """Verify on_enter waits for participant + settle delay without immediate fire, and bare hello/hi replies cleanly at 0 tokens."""
    from agent.concierge import is_bare_greeting

    # 1. Bare greeting classifier handles STT variants without hijacking real questions
    for g in ("hello", "Heelo", "hii", "Hii!", "hey", "hello hello", "Namaste", "नमस्कार"):
        assert is_bare_greeting(g) is True, f"Expected bare greeting match: {g}"
    for q in ("Hello, kis se baat ho rahi hai?", "Hi I want to book an appointment", "Hello Sunday hours?"):
        assert is_bare_greeting(q) is False, f"Question must NOT be caught by bare greeting: {q}"

    # 2. Delayed on_enter waits for caller participant + settle delay (does NOT speak immediately on touch)
    ready_event = asyncio.Event()
    spoken: list[tuple[str, bool, bool]] = []
    emitted: list[tuple[str, dict]] = []

    class _FakeSession:
        def say(self, text: str, *, add_to_chat_ctx: bool = True, allow_interruptions: bool = True):
            spoken.append((text, add_to_chat_ctx, allow_interruptions))

    agent = ClinicConcierge(
        on_telemetry=lambda ev, pl, _tid: emitted.append((ev, pl)),
        wait_until_caller_ready=ready_event.wait,
        greeting_delay_seconds=0.15,
    )
    monkeypatch.setattr(ClinicConcierge, "session", property(lambda _self: _FakeSession()))
    monkeypatch.delenv("RUN_LIVE_EVALS", raising=False)

    await agent.on_enter()
    await asyncio.sleep(0.05)
    assert spoken == []  # Did not fire before caller participant joined!

    ready_event.set()
    await asyncio.sleep(0.05)
    assert spoken == []  # Did not fire before settle delay elapsed!

    await asyncio.sleep(0.20)
    assert len(spoken) == 1
    assert "Apex Care Clinic" in spoken[0][0]
    assert spoken[0][1] is True and spoken[0][2] is True
    assert any(ev == "welcome_greeting" for ev, _ in emitted)

    # 3. Caller replying just 'Heelo' / 'Hii' after welcome gets concise non-repetitive guidance with 0 external tokens
    ctx_after = ChatContext(
        items=[
            ChatMessage(role="system", content=["sys"]),
            ChatMessage(role="user", content=["Heelo"]),
        ]
    )
    chunks = [c async for c in agent.llm_node(ctx_after, [], None)]
    reply = "".join((c.delta.content or "") for c in chunks if getattr(c, "delta", None))
    assert "book" in reply.lower() or "doctors" in reply.lower()
    assert any(ev == "bare_greeting" and pl.get("after_welcome") is True for ev, pl in emitted)

    # 4. If caller speaks first before settle delay completes, delayed welcome aborts cleanly without overlapping
    spoken2: list[str] = []

    class _FakeSession2:
        def say(self, text: str, **_kw):
            spoken2.append(text)

    agent2 = ClinicConcierge(greeting_delay_seconds=0.25)
    monkeypatch.setattr(ClinicConcierge, "session", property(lambda _self: _FakeSession2()))
    await agent2.on_enter()
    agent2.note_caller_activity()
    await asyncio.sleep(0.30)
    assert spoken2 == []


@pytest.mark.asyncio
async def test_standby_preconnect_tts_smoothing_sarvam_wav_routing_and_marathi_nlu(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Verify background standby lifecycle, 20ms PCM smoothing, Sarvam WAV/24kHz/language routing, and Marathi sync/NLU."""
    import importlib
    from fastapi.testclient import TestClient
    from livekit import rtc
    from livekit.agents import tokenize
    from livekit.agents.types import USERDATA_TTS_STARTED_TIME
    from livekit.agents.voice.transcription import synchronizer as sync_mod
    import backend.main as bm
    from agent.concierge import (
        TTS_FRAME_MS,
        TTS_PREBUFFER_MS,
        ClinicConcierge,
        multilingual_hyphenate_word,
        smooth_tts_frame_stream,
    )
    from agent.fallbacks import get_safe_mode_callback_speech
    from agent.providers import (
        apply_tts_language_routing,
        build_tts,
        resolve_sarvam_tts_options,
    )
    from agent.worker import install_multilingual_transcript_hyphenator
    from backend.nlu import parse_caller_query, parse_time_code, resolve_date_target

    # 1. Backend standby session does NOT inflate total_calls or leak into overview until /activate
    monkeypatch.setenv("VERIDESK_DB_PATH", str(tmp_path / "standby_sync_test.db"))
    monkeypatch.setenv("OPERATOR_KEY", "test-op-standby")
    importlib.reload(bm)
    client = TestClient(bm.app)
    try:
        st_res = client.post("/api/call/start?standby=true").json()
        st_tok = st_res["session_token"]
        st_sec = st_res["call_secret"]
        assert st_res["standby"] is True

        ov_before = client.get("/api/overview").json()
        assert ov_before["metrics"]["total_calls"] == 0
        assert ov_before["active_session_token"] is None

        # Wrong/missing secret cannot activate
        assert client.post(f"/api/call/{st_tok}/activate").status_code == 401
        act = client.post(f"/api/call/{st_tok}/activate", headers={"X-Call-Secret": st_sec})
        assert act.status_code == 200 and act.json()["status"] == "ACTIVE"

        ov_after = client.get("/api/overview").json()
        assert ov_after["metrics"]["total_calls"] == 1
    finally:
        bm.conn.close()

    # 2. Standby ClinicConcierge stays silent on_enter until activate_call() fires immediately
    spoken_standby: list[str] = []

    class _FakeStandbySession:
        def say(self, text: str, **_kw):
            spoken_standby.append(text)

    standby_agent = ClinicConcierge(standby=True, greeting_delay_seconds=0.0)
    monkeypatch.setattr(ClinicConcierge, "session", property(lambda _self: _FakeStandbySession()))
    monkeypatch.delenv("RUN_LIVE_EVALS", raising=False)
    await standby_agent.on_enter()
    assert spoken_standby == []
    assert standby_agent.activate_call() is True
    assert len(spoken_standby) == 1 and "Apex Care Clinic" in spoken_standby[0]

    # 3. Sarvam TTS uses inline WAV @ 24kHz + 320-char chunks + dynamic native voice routing
    monkeypatch.setenv("SARVAM_API_KEY", "sk-sarvam-test")
    monkeypatch.setenv("SPEECH_PROVIDER", "sarvam")
    monkeypatch.setenv("SARVAM_TTS_MODEL", "bulbul:v4-flash")
    tts_inst = build_tts("sarvam")
    assert tts_inst._opts.output_audio_codec == "wav"
    assert tts_inst._opts.speech_sample_rate == 24000
    assert tts_inst._opts.min_buffer_size == 30
    assert tts_inst._opts.max_chunk_length == 320
    assert resolve_sarvam_tts_options("mr") == ("mr-IN", "ishita_mr_conversational")
    assert resolve_sarvam_tts_options("hi") == ("hi-IN", "simran_hi_conversation")
    assert resolve_sarvam_tts_options("mr", model="bulbul:v3") == ("mr-IN", "ishita")
    apply_tts_language_routing(tts_inst, "sarvam", "mr")
    assert str(tts_inst._opts.target_language_code) == "mr-IN"
    assert tts_inst._opts.speaker == "ishita_mr_conversational"
    apply_tts_language_routing(tts_inst, "sarvam", "en")
    assert str(tts_inst._opts.target_language_code) == "en-IN"

    # 4. 20ms PCM smoother + 120ms pre-buffer normalizes jagged 160ms burst frames cleanly
    sample_rate = 24000
    burst_samples = (sample_rate * 160) // 1000  # single 160ms burst chunk

    async def _bursty_frames():
        f1 = rtc.AudioFrame(
            data=b"\x01\x00" * burst_samples,
            sample_rate=sample_rate,
            num_channels=1,
            samples_per_channel=burst_samples,
        )
        f1.userdata[USERDATA_TTS_STARTED_TIME] = 123.45
        yield f1

    smoothed = [f async for f in smooth_tts_frame_stream(_bursty_frames(), prebuffer_ms=120.0, frame_ms=20)]
    assert len(smoothed) == 8  # 160ms split cleanly into 8 x 20ms frames
    assert all(f.samples_per_channel == 480 for f in smoothed)
    assert smoothed[0].userdata.get(USERDATA_TTS_STARTED_TIME) == 123.45

    # 5. Devanagari + English syllable hyphenator (no recursion) + native Marathi NLU + 4-lang Safe-Mode lines
    install_multilingual_transcript_hyphenator()
    assert len(multilingual_hyphenate_word("अपॉइंटमेंट")) >= 4
    assert sync_mod.tokenize.basic.hyphenate_word is not multilingual_hyphenate_word
    assert multilingual_hyphenate_word("appointment") == sync_mod.tokenize.basic.hyphenate_word("appointment")
    assert sync_mod.TranscriptSynchronizer.__init__.__kwdefaults__["hyphenate_word"] is multilingual_hyphenate_word

    dates = ["2026-12-06T10:00:00+05:30", "2026-12-07T11:00:00+05:30"]
    assert resolve_date_target("उद्या सकाळी", dates) == "2026-12-06"
    assert resolve_date_target("परवा संध्याकाळी", dates) == "2026-12-07"
    assert parse_time_code("संध्याकाळी साडेचार वाजता") == "1630"
    assert parse_caller_query("हो नक्की बुक करा", dates)["confirmed"] is True
    assert "डेस्ककडे" in get_safe_mode_callback_speech("mr")
    assert "डेस्क पर" in get_safe_mode_callback_speech("hi")

    # 6. Voice smoothness & Deepgram TTSv2 sentence tokenization & startup prewarming
    assert TTS_FRAME_MS == 50
    assert TTS_PREBUFFER_MS == 140.0

    async def _burst_200ms():
        samples_200 = (sample_rate * 200) // 1000
        yield rtc.AudioFrame(
            data=b"\x02\x00" * samples_200,
            sample_rate=sample_rate,
            num_channels=1,
            samples_per_channel=samples_200,
        )

    default_smoothed = [f async for f in smooth_tts_frame_stream(_burst_200ms())]
    assert len(default_smoothed) == 4  # 200ms split into 4 x 50ms LiveKit-aligned frames
    assert all(f.samples_per_channel == 1200 for f in default_smoothed)

    monkeypatch.setenv("DEEPGRAM_API_KEY", "dg-test-key-12345")
    dg_tts = build_tts("deepgram")
    assert isinstance(getattr(dg_tts._opts, "word_tokenizer", None), tokenize.basic.SentenceTokenizer)

    from agent.providers import build_vad_and_turn_handling

    _, th = build_vad_and_turn_handling("deepgram")
    assert th["turn_detection"] == "vad"
    assert th["interruption"]["min_words"] == 1

    worker_src = Path(__file__).resolve().parents[1] / "agent" / "worker.py"
    worker_text = worker_src.read_text(encoding="utf-8")
    assert "aec_warmup_duration=0.0" in worker_text
    assert "pre_connect_audio=False" in worker_text
    assert "transcription_speed_factor=1.0" in worker_text
    assert "llm_chain" in worker_text and "warm_tts_pool" in worker_text







