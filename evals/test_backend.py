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
        assert type(build_tts()).__name__ == "TTS"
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





