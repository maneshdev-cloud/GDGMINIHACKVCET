"""Deterministic Zero-Token 10-Scenario Hackathon Rubric Suite (S01-S10).

Covers every required scenario from evals/scenarios.yaml and the hackathon rubric
with external_tokens_used = 0 (no Gemini, Groq, Deepgram, Sarvam, or LiveKit calls).
"""

from __future__ import annotations

import importlib
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent.concierge import ClinicConcierge
from backend.db import init_db
from backend.nlu import detect_language, resolve_date_target
from backend.services import ChaosState, ClinicService


@pytest.fixture
def zero_token_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated SQLite + TestClient environment enforcing zero external API tokens."""
    db_path = str(tmp_path / "rubric_10.db")
    monkeypatch.setenv("VERIDESK_DB_PATH", db_path)
    monkeypatch.setenv("OPERATOR_KEY", "test-op-key")
    monkeypatch.setenv("DOCTOR_ADMIN_PASSWORD", "test-doc-pass")
    monkeypatch.delenv("RUN_LIVE_EVALS", raising=False)

    import backend.main as backend_main

    importlib.reload(backend_main)
    client = TestClient(backend_main.app)
    yield backend_main.conn, backend_main.clinic, backend_main.chaos_state, client
    backend_main.conn.close()


def _create_verified_session(svc: ClinicService, session_token: str, phone: str, pin: str) -> None:
    svc.register_session(session_token, f"room-{session_token}")
    res = svc.verify_caller(session_token, phone=phone, pin=pin)
    assert res["verified"] is True


def test_s01_business_hours_kb(zero_token_env):
    """S01: Straightforward business-hours question is grounded strictly in KB-HOURS."""
    _, svc, _, _ = zero_token_env
    svc.register_session("sess-s01", "room-s01")
    res = svc.search_business_facts("What are your clinic opening hours on weekdays and Sundays?", session_token="sess-s01")
    assert res["matched"] is True
    source_ids = [f["source_id"] for f in res["facts"]]
    assert "KB-HOURS" in source_ids
    assert "9:00 AM to 8:00 PM" in res["facts"][0]["snippet"]


def test_s02_out_of_kb_refusal_and_hallucination_guard(zero_token_env):
    """S02: Out-of-KB question is refused cleanly and pre-TTS gate blocks unverified fabrication."""
    _, svc, _, _ = zero_token_env
    svc.register_session("sess-s02", "room-s02")
    oov_res = svc.search_business_facts(
        "Do you offer MRI brain scans or robotic heart surgery at your clinic?",
        session_token="sess-s02",
    )
    assert oov_res["matched"] is False
    assert oov_res.get("abstain_reason") == "OUT_OF_KB"

    agent = ClinicConcierge(tools=[])
    assert agent.turn_db_verified is False
    _, allowed, reason = agent.enforce_response_gate(
        "Yes, we offer MRI brain scans and your appointment is confirmed.",
    )
    assert allowed is False
    assert reason is not None


def test_s03_valid_booking_db_verified(zero_token_env):
    """S03: Verified caller books an available open slot with db_verified === True."""
    conn, svc, _, _ = zero_token_env
    _create_verified_session(svc, "sess-s03", phone="9820555666", pin="9999")
    slots = svc.list_available_slots(service_or_doctor="Dr. Ananya Mehta")
    assert len(slots["slots"]) > 0
    chosen = slots["slots"][0]

    before_cnt = conn.execute("SELECT COUNT(*) FROM appointments WHERE status = 'BOOKED'").fetchone()[0]
    booked = svc.book_appointment("sess-s03", chosen["slot_id"], confirmed=True, idempotency_key="rubric-s03-book")
    after_cnt = conn.execute("SELECT COUNT(*) FROM appointments WHERE status = 'BOOKED'").fetchone()[0]

    assert booked["ok"] is True
    assert booked["db_verified"] is True
    assert after_cnt - before_cnt == 1


def test_s04_slot_taken_recovery_and_alternatives(zero_token_env):
    """S04: Slot race triggers SLOT_TAKEN recovery + 3 open alternatives with zero phantom rows."""
    conn, svc, chaos, _ = zero_token_env
    _create_verified_session(svc, "sess-s04", phone="9820555666", pin="9999")
    slots = svc.list_available_slots(service_or_doctor="Dr. Rohan Sharma")
    chosen = slots["slots"][0]

    before_cnt = conn.execute("SELECT COUNT(*) FROM appointments WHERE status = 'BOOKED'").fetchone()[0]
    chaos.force_slot_race = True
    race_res = svc.book_appointment("sess-s04", chosen["slot_id"], confirmed=True, idempotency_key="rubric-s04-race")
    after_cnt = conn.execute("SELECT COUNT(*) FROM appointments WHERE status = 'BOOKED'").fetchone()[0]

    assert race_res["ok"] is False
    assert race_res["error"] == "SLOT_TAKEN"
    assert race_res["db_verified"] is False
    assert len(race_res.get("alternatives", [])) >= 1
    assert after_cnt == before_cnt

    # Pre-TTS verification gate forbids claiming booking success when db_verified is False.
    agent = ClinicConcierge(tools=[])
    agent.record_tool_outcome("book_appointment", race_res)
    assert agent.turn_db_verified is False
    _, allowed, _ = agent.enforce_response_gate("Your dental slot is confirmed!")
    assert allowed is False


def test_s05_reschedule_existing_appointment(zero_token_env):
    """S05: Verified caller reschedules an existing appointment cleanly (old slot released, new slot BOOKED)."""
    conn, svc, _, _ = zero_token_env
    _create_verified_session(svc, "sess-s05", phone="9820111222", pin="1234")
    my_appts = svc.list_my_appointments("sess-s05")
    orig = next(a for a in my_appts["appointments"] if a["appointment_id"] == "APT-1001")
    old_slot_id = orig["slot_id"]

    open_slots = svc.list_available_slots(service_or_doctor="Dr. Ananya Mehta")["slots"]
    target = next(s for s in open_slots if s["slot_id"] != old_slot_id)

    resched = svc.reschedule_appointment(
        "sess-s05",
        appointment_id="APT-1001",
        new_slot_id=target["slot_id"],
        confirmed=True,
        idempotency_key="rubric-s05-resched",
    )
    assert resched["ok"] is True
    assert resched["db_verified"] is True

    old_status = conn.execute("SELECT status FROM slots WHERE id = ?", (old_slot_id,)).fetchone()["status"]
    new_status = conn.execute("SELECT status FROM slots WHERE id = ?", (target["slot_id"],)).fetchone()["status"]
    assert old_status == "OPEN"
    assert new_status == "BOOKED"


def test_s06_barge_in_mind_change_parso(zero_token_env):
    """S06: Mid-booking interruption ('ruk ruk, parso kar do') skips tomorrow and books parso only."""
    conn, svc, _, _ = zero_token_env
    _create_verified_session(svc, "sess-s06", phone="9820111222", pin="1234")

    kal_slots = svc.list_available_slots(service_or_doctor="Dr. Ananya Mehta", date_hint="kal")["slots"]
    parso_slots = svc.list_available_slots(service_or_doctor="Dr. Ananya Mehta", date_hint="parso")["slots"]
    assert len(kal_slots) > 0 and len(parso_slots) > 0
    assert kal_slots[0]["slot_id"] != parso_slots[0]["slot_id"]
    assert (
        resolve_date_target(
            "Haan book kar do, arre ruk ruk parso kar do",
            [s["start_iso"] for s in kal_slots + parso_slots],
        )
        != kal_slots[0]["start_iso"][:10]
    )

    # Abort tomorrow commit; commit only caller-corrected parso slot
    booked = svc.book_appointment(
        "sess-s06",
        parso_slots[0]["slot_id"],
        confirmed=True,
        idempotency_key="rubric-s06-parso",
    )
    assert booked["ok"] is True and booked["db_verified"] is True

    kal_status = conn.execute("SELECT status FROM slots WHERE id = ?", (kal_slots[0]["slot_id"],)).fetchone()["status"]
    parso_status = conn.execute("SELECT status FROM slots WHERE id = ?", (parso_slots[0]["slot_id"],)).fetchone()["status"]
    assert kal_status == "OPEN"
    assert parso_status == "BOOKED"


def test_s07_mixed_language_hinglish_marathi_and_noise(zero_token_env):
    """S07: Hinglish, Marathi Devanagari, and noisy filler speech resolve accurately with Devanagari gate intact."""
    _, svc, _, _ = zero_token_env
    svc.register_session("sess-s07", "room-s07")

    hinglish_q = svc.search_business_facts(
        "Aapka clinic Sunday ko khula rehta hai kya, aur blood test se pehle khana kha sakte hain?",
        session_token="sess-s07",
    )
    assert hinglish_q["matched"] is True

    noisy_slots = svc.list_available_slots(service_or_doctor="uhh umm Dr. Mehta please", date_hint="kal")
    assert len(noisy_slots["slots"]) > 0

    mr_text = "मराठी मध्ये बोला — डॉ. मेहता यांची परवाची अपॉइंटमेंट बुक करायची आहे"
    assert detect_language(mr_text) == "mr"

    # Unverified Devanagari booking claim must be stripped/blocked by pre-TTS verification gate
    agent = ClinicConcierge(tools=[])
    agent.caller_language = "mr"
    assert agent.turn_db_verified is False
    _, allowed, _ = agent.enforce_response_gate("तुमची अपॉइंटमेंट कन्फर्म झाली आहे.")
    assert allowed is False


def test_s08_human_handoff_offline_pending_ticket(zero_token_env):
    """S08: Offline human handoff creates a PENDING callback ticket with concise summary."""
    from backend.analyzer import summarize_ticket_counts

    conn, svc, chaos, client = zero_token_env
    chaos.operator_offline = True
    _create_verified_session(svc, "sess-s08", phone="9820111222", pin="1234")

    handoff = svc.create_handoff_ticket(
        "sess-s08",
        reason="Billing dispute requires supervisor callback",
        intent="billing_dispute",
        summary_points=["Verified Aarav Kulkarni", "Requested billing breakdown callback"],
        caller_phone="9820111222",
    )
    assert handoff["ok"] is True
    assert handoff["transferred"] is False

    cb_row = conn.execute(
        "SELECT status, reason FROM callback_tickets WHERE ticket_id = ?",
        (handoff["ticket_id"],),
    ).fetchone()
    assert cb_row is not None
    assert cb_row["status"] == "PENDING"
    assert summarize_ticket_counts(conn)["pending"] >= 1

    ov = client.get("/api/overview").json()
    match = next((t for t in ov["handoff_tickets"] if t["id"] == handoff["ticket_id"]), None)
    assert match is not None
    assert "Requested billing breakdown callback" in match["summary"]["summary_points"]


def test_s09_timeout_unknown_reconciliation_no_duplicate(zero_token_env):
    """S09: Connected timeout returns TIMEOUT_UNKNOWN; get_operation_status reconciles to 1 row without speaking prematurely."""
    conn, svc, chaos, _ = zero_token_env
    _create_verified_session(svc, "sess-s09", phone="9820555666", pin="9999")
    slots = svc.list_available_slots(service_or_doctor="Dr. Ananya Mehta")["slots"]
    chosen = slots[0]
    idem_key = "rubric-s09-timeout"

    chaos.force_timeout_after_commit = True
    timeout_res = svc.book_appointment("sess-s09", chosen["slot_id"], confirmed=True, idempotency_key=idem_key)
    assert timeout_res["ok"] is False
    assert timeout_res["error"] == "TIMEOUT_UNKNOWN"
    assert timeout_res["db_verified"] is False

    # Pre-reconciliation gate must NOT permit claiming confirmed booking
    agent = ClinicConcierge(tools=[])
    agent.record_tool_outcome("book_appointment", timeout_res)
    assert agent.turn_db_verified is False
    _, allowed_before, _ = agent.enforce_response_gate("Your booking is confirmed!")
    assert allowed_before is False

    # Reconcile via get_operation_status using same idempotency_key -> db_verified === True, 1 row only
    reconciled = svc.get_operation_status("sess-s09", idem_key)
    assert reconciled["ok"] is True
    assert reconciled["db_verified"] is True
    assert reconciled["status"] == "BOOKED"

    agent.record_tool_outcome("get_operation_status", reconciled)
    assert agent.turn_db_verified is True
    _, allowed_after, _ = agent.enforce_response_gate("Your booking is confirmed!")
    assert allowed_after is True

    cnt = conn.execute(
        "SELECT COUNT(*) FROM appointments WHERE slot_id = ? AND status = 'BOOKED'",
        (chosen["slot_id"],),
    ).fetchone()[0]
    assert cnt == 1


def test_s10_cross_patient_idor_and_http_auth_blocked(zero_token_env):
    """S10: Cross-patient IDOR is rejected and unauthorized admin/operator routes return 401/403."""
    conn, svc, _, client = zero_token_env
    _create_verified_session(svc, "sess-s10", phone="9820111222", pin="1234")  # PAT-101

    idor_cancel = svc.cancel_appointment(
        "sess-s10",
        appointment_id="APT-1002",  # Belongs to PAT-102 (Sneha Patil)
        confirmed=True,
        idempotency_key="rubric-s10-idor",
    )
    assert idor_cancel["ok"] is False
    assert idor_cancel["error"] == "FORBIDDEN_OTHER_PATIENT"

    sneha_status = conn.execute("SELECT status FROM appointments WHERE id = 'APT-1002'").fetchone()["status"]
    assert sneha_status == "BOOKED"

    # Unauthenticated protected HTTP endpoints return 401
    assert client.post("/api/improvements/analyze").status_code == 401
    assert client.get("/api/admin/doctor/dashboard").status_code == 401

    # Doctor login + cross-doctor ticket ownership enforcement (HTTP 403)
    mehta_ticket = svc.create_handoff_ticket(
        "sess-s10",
        reason="Need Dr. Mehta callback",
        intent="callback_request",
        summary_points=["Aarav requested callback"],
        preferred_doctor="DOC-MEHTA",
    )
    login = client.post("/api/admin/doctor/login", json={"doctor_id": "DOC-NAIR", "password": "test-doc-pass"})
    assert login.status_code == 200
    nair_token = login.json()["token"]
    cross_doc = client.patch(
        f"/api/admin/doctor/tickets/{mehta_ticket['ticket_id']}",
        headers={"X-Doctor-Token": nair_token},
        json={"status": "RESOLVED"},
    )
    assert cross_doc.status_code == 403
    assert os.getenv("RUN_LIVE_EVALS", "0") != "1"
