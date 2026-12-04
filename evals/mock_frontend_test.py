r"""Zero-token real-time end-to-end simulation against the live VeriDesk backend & frontend.

Usage:
    .\.venv\Scripts\python.exe evals\mock_frontend_test.py --pause 2

Guarantees:
    - Does NOT start agent/worker.py.
    - Consumes 0 Gemini, 0 Deepgram, 0 Sarvam, and 0 LiveKit tokens.
    - Uses real local FastAPI REST, /mcp Streamable HTTP tools, and SQLite DB transactions.
    - Streams realistic telemetry to /api/internal/session/{token}/event so the live React UI
      animates ThinkingPill, Live Transcript, Status & Actions, and Your Appointments in real time.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.db import get_db_path  # noqa: E402

try:
    from zoneinfo import ZoneInfo

    IST = ZoneInfo("Asia/Kolkata")
except Exception:
    IST = timezone(timedelta(hours=5, minutes=30), name="IST")


def _now_ts() -> str:
    return datetime.now(IST).isoformat(timespec="seconds")


class DualLogger:
    """Write timestamped simulation logs to both stdout and a log file with immediate flush."""

    def __init__(self, log_path: Path) -> None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self._fp = log_path.open("w", encoding="utf-8")

    def log(self, message: str) -> None:
        line = f"[{_now_ts()}] {message}"
        print(line, flush=True)
        self._fp.write(line + "\n")
        self._fp.flush()

    def close(self) -> None:
        self._fp.close()


def _parse_mcp_result(result: Any) -> dict[str, Any]:
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        # FastMCP wraps plain dict returns under "result" or directly as keys.
        if "result" in structured and isinstance(structured["result"], dict) and len(structured) == 1:
            return structured["result"]
        return structured
    texts: list[str] = []
    for item in getattr(result, "content", []) or []:
        txt = getattr(item, "text", None)
        if txt:
            texts.append(txt)
    joined = "\n".join(texts).strip()
    if not joined:
        return {}
    try:
        parsed = json.loads(joined)
        return parsed if isinstance(parsed, dict) else {"raw": parsed}
    except json.JSONDecodeError:
        return {"raw": joined}


def _verify_endpoint(
    client: httpx.Client,
    url: str,
    logger: DualLogger,
) -> httpx.Response:
    resp = client.get(url)
    logger.log(f"HTTP GET {url} -> {resp.status_code}")
    if resp.status_code != 200:
        raise RuntimeError(f"Expected HTTP 200 from {url}, got {resp.status_code}: {resp.text[:200]}")
    return resp


def _emit_event(
    client: httpx.Client,
    base_url: str,
    session_token: str,
    op_headers: dict[str, str],
    event_type: str,
    payload: dict[str, Any],
    turn_id: int,
    logger: DualLogger,
) -> None:
    url = f"{base_url}/api/internal/session/{session_token}/event"
    resp = client.post(
        url,
        headers=op_headers,
        json={"event_type": event_type, "payload": payload, "turn_id": turn_id},
    )
    summary = json.dumps(payload, ensure_ascii=False)
    if len(summary) > 180:
        summary = summary[:177] + "..."
    logger.log(f"TELEMETRY POST {event_type} (turn={turn_id}) -> HTTP {resp.status_code} | {summary}")
    if resp.status_code != 200:
        raise RuntimeError(f"Telemetry POST failed ({resp.status_code}): {resp.text[:200]}")


def _set_chaos(
    client: httpx.Client,
    base_url: str,
    op_headers: dict[str, str],
    logger: DualLogger,
    *,
    force_slot_race: bool = False,
    force_timeout_after_commit: bool = False,
    operator_offline: bool = False,
) -> dict[str, Any]:
    url = f"{base_url}/api/chaos"
    body = {
        "force_slot_race": force_slot_race,
        "force_timeout_after_commit": force_timeout_after_commit,
        "operator_offline": operator_offline,
    }
    resp = client.post(url, headers=op_headers, json=body)
    logger.log(f"HTTP POST {url} {body} -> HTTP {resp.status_code}")
    if resp.status_code != 200:
        raise RuntimeError(f"Chaos toggle failed ({resp.status_code}): {resp.text[:200]}")
    return resp.json()


def _pause_beat(pause_sec: float, label: str, logger: DualLogger) -> None:
    if pause_sec > 0:
        logger.log(f"PAUSE {pause_sec:.1f}s -> observing UI state: {label}")
        time.sleep(pause_sec)


async def _call_mcp_tool(
    mcp_session: ClientSession,
    name: str,
    args: dict[str, Any],
    logger: DualLogger,
) -> dict[str, Any]:
    res = await mcp_session.call_tool(name, args)
    parsed = _parse_mcp_result(res)
    compact = json.dumps(parsed, ensure_ascii=False)
    if len(compact) > 260:
        compact = compact[:257] + "..."
    logger.log(f"MCP TOOL {name}({json.dumps(args, ensure_ascii=False)}) -> {compact}")
    return parsed


async def run_simulation(args: argparse.Namespace) -> None:
    load_dotenv()
    operator_key = os.getenv("OPERATOR_KEY", "veridesk-op-demo").strip() or "veridesk-op-demo"
    op_headers = {"X-Operator-Key": operator_key}
    base_url = args.backend_url.rstrip("/")
    frontend_url = args.frontend_url.rstrip("/")
    pause_sec = max(0.0, float(args.pause))
    run_id = uuid.uuid4().hex[:6].upper()

    logger = DualLogger(Path(args.log_file))
    logger.log("=== VeriDesk Zero-Token Live UI & SQLite Simulation START ===")
    logger.log(f"run_id={run_id} | pause={pause_sec:.1f}s | backend={base_url} | frontend={frontend_url}")
    logger.log("token_policy: external_tokens_used=0 (0 Gemini, 0 Deepgram, 0 Sarvam, 0 LiveKit tokens; agent/worker.py NOT started)")

    try:
        with httpx.Client(trust_env=False, timeout=10.0) as client:
            # ------------------------------------------------------------------
            # 0. Verify HTTP 200 OK on both Backend & Frontend and start dry-run session
            # ------------------------------------------------------------------
            logger.log("--- Phase 0: Server Health & Zero-Token Session Start ---")
            health = _verify_endpoint(client, f"{base_url}/api/health", logger).json()
            logger.log(f"Health payload: {json.dumps(health)}")
            _verify_endpoint(client, f"{base_url}/", logger)
            _verify_endpoint(client, f"{frontend_url}/", logger)
            _verify_endpoint(client, f"{frontend_url}/api/health", logger)
            overview_before = _verify_endpoint(client, f"{base_url}/api/overview", logger).json()

            if args.reset:
                reset_resp = client.post(f"{base_url}/api/demo/reset", headers=op_headers)
                logger.log(f"HTTP POST {base_url}/api/demo/reset -> {reset_resp.status_code}")

            # Reset any leftover chaos switches cleanly before running
            _set_chaos(client, base_url, op_headers, logger)

            start_resp = client.post(f"{base_url}/api/call/start?dry_run=true")
            logger.log(f"HTTP POST {base_url}/api/call/start?dry_run=true -> HTTP {start_resp.status_code}")
            if start_resp.status_code != 200:
                raise RuntimeError(f"/api/call/start?dry_run=true failed: {start_resp.text}")
            start_data = start_resp.json()
            if not start_data.get("zero_token") or start_data.get("token") is not None:
                raise RuntimeError(f"Expected zero_token=True and token=None, got: {start_data}")
            session_token = str(start_data["session_token"])
            logger.log(f"Active zero-token session_token={session_token} room={start_data['room_name']} (LiveKit tokens minted: 0)")
            logger.log(f"Overview active_session_token check pending browser poll (1000ms)")

            # Streamable HTTP MCP client scoped to this call session_token
            async with httpx.AsyncClient(
                trust_env=False,
                timeout=15.0,
                headers={"Authorization": f"Bearer {session_token}"},
            ) as mcp_http:
                async with streamable_http_client(f"{base_url}/mcp", http_client=mcp_http) as (
                    read_stream,
                    write_stream,
                ):
                    async with ClientSession(read_stream, write_stream) as mcp_session:
                        await mcp_session.initialize()
                        logger.log(f"MCP Streamable HTTP session initialized cleanly on {base_url}/mcp")

                        # Ensure at least 2 open slots exist for Step 2 + Step 3; auto-reset if exhausted
                        probe_slots = await _call_mcp_tool(
                            mcp_session,
                            "list_available_slots",
                            {"service_or_doctor": "Dr. Mehta", "date_hint": ""},
                            logger,
                        )
                        if len(probe_slots.get("slots", [])) < 2:
                            logger.log("Fewer than 2 open Dr. Mehta slots available; resetting clinic demo schedule cleanly.")
                            reset_resp = client.post(f"{base_url}/api/demo/reset", headers=op_headers)
                            logger.log(f"HTTP POST {base_url}/api/demo/reset -> HTTP {reset_resp.status_code}")
                            start_resp = client.post(f"{base_url}/api/call/start?dry_run=true")
                            logger.log(f"HTTP POST {base_url}/api/call/start?dry_run=true -> HTTP {start_resp.status_code}")
                            session_token = str(start_resp.json()["session_token"])
                            logger.log(f"Refreshed zero-token session_token={session_token}")

            # Open fresh MCP session bound to final session_token (guaranteed >= 2 open slots)
            async with httpx.AsyncClient(
                trust_env=False,
                timeout=15.0,
                headers={"Authorization": f"Bearer {session_token}"},
            ) as mcp_http:
                async with streamable_http_client(f"{base_url}/mcp", http_client=mcp_http) as (
                    read_stream,
                    write_stream,
                ):
                    async with ClientSession(read_stream, write_stream) as mcp_session:
                        await mcp_session.initialize()

                        # ----------------------------------------------------------
                        # Step 1: Listening -> Thinking -> search_business_facts + transcript
                        # ----------------------------------------------------------
                        logger.log("--- Step 1: Listening -> Thinking -> search_business_facts (Clinic Hours & Fees) ---")
                        _emit_event(client, base_url, session_token, op_headers, "state_change", {"state": "LISTENING"}, 1, logger)
                        _pause_beat(pause_sec, "ThinkingPill = Listening", logger)

                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "transcript",
                            {
                                "role": "user",
                                "text": "Hi VeriDesk, what are Apex Care Clinic's opening hours and consultation fee for Dr. Mehta?",
                            },
                            1,
                            logger,
                        )
                        kb_res = await _call_mcp_tool(
                            mcp_session,
                            "search_business_facts",
                            {"query": "clinic opening hours and fees"},
                            logger,
                        )
                        if not kb_res.get("matched"):
                            raise RuntimeError(f"Expected KB match for clinic hours, got: {kb_res}")

                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "tool_result",
                            {"tool": "search_business_facts", "output": kb_res},
                            1,
                            logger,
                        )
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "state_change",
                            {"state": "THINKING", "tool": "search_business_facts"},
                            1,
                            logger,
                        )
                        _pause_beat(pause_sec, "ThinkingPill & Status = Checking clinic info", logger)

                        _emit_event(client, base_url, session_token, op_headers, "state_change", {"state": "SPEAKING"}, 1, logger)
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "transcript",
                            {
                                "role": "assistant",
                                "text": (
                                    "Apex Care Clinic Vasai is open Monday to Saturday, 9:00 AM to 8:00 PM IST. "
                                    "A General Physician consultation with Dr. Ananya Mehta is Rs. 500."
                                ),
                            },
                            1,
                            logger,
                        )
                        _pause_beat(pause_sec, "Step 1 grounded clinic response delivered", logger)

                        # ----------------------------------------------------------
                        # Step 2: Verify PAT-101 (PIN 1234) -> list_available_slots -> book_appointment -> DB_VERIFIED
                        # ----------------------------------------------------------
                        logger.log("--- Step 2: Verify PAT-101 (PIN 1234) -> list_available_slots -> book_appointment -> DB_VERIFIED ---")
                        _emit_event(client, base_url, session_token, op_headers, "state_change", {"state": "LISTENING"}, 2, logger)
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "transcript",
                            {
                                "role": "user",
                                "text": "Please verify me — Aarav Kulkarni, phone 9820111222, PIN 1234 — and book the next open Dr. Mehta slot.",
                            },
                            2,
                            logger,
                        )

                        verify_res = await _call_mcp_tool(
                            mcp_session,
                            "verify_caller",
                            {"phone": "9820111222", "pin": "1234"},
                            logger,
                        )
                        if not verify_res.get("verified") or verify_res.get("patient_id") != "PAT-101":
                            raise RuntimeError(f"Caller verification failed: {verify_res}")
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "tool_result",
                            {"tool": "verify_caller", "output": verify_res},
                            2,
                            logger,
                        )

                        slots_res = await _call_mcp_tool(
                            mcp_session,
                            "list_available_slots",
                            {"service_or_doctor": "Dr. Mehta", "date_hint": ""},
                            logger,
                        )
                        open_slots = slots_res.get("slots", [])
                        if not open_slots:
                            raise RuntimeError("No open Dr. Mehta slots available to book.")
                        primary_slot = open_slots[0]

                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "tool_result",
                            {"tool": "list_available_slots", "output": slots_res},
                            2,
                            logger,
                        )
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "state_change",
                            {"state": "THINKING", "tool": "list_available_slots"},
                            2,
                            logger,
                        )
                        _pause_beat(pause_sec, "ThinkingPill & Status = Searching slots", logger)

                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "state_change",
                            {"state": "PROPOSED", "slot_id": primary_slot["slot_id"]},
                            2,
                            logger,
                        )
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "transcript",
                            {
                                "role": "assistant",
                                "text": (
                                    f"Identity verified for Aarav Kulkarni. I have {primary_slot['doctor_name']} open on "
                                    f"{primary_slot['date_label']} at {primary_slot['time_label']} (Rs. {primary_slot['fee_inr']}). "
                                    "Would you like me to confirm this booking?"
                                ),
                            },
                            2,
                            logger,
                        )
                        _pause_beat(pause_sec, "Awaiting caller confirmation", logger)

                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "transcript",
                            {"role": "user", "text": "Yes, please confirm that appointment."},
                            2,
                            logger,
                        )
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "state_change",
                            {"state": "THINKING", "tool": "book_appointment"},
                            2,
                            logger,
                        )

                        book_res = await _call_mcp_tool(
                            mcp_session,
                            "book_appointment",
                            {
                                "slot_id": primary_slot["slot_id"],
                                "confirmed": True,
                                "idempotency_key": f"mock-book-{run_id}-1",
                                "notes": "Zero-token live frontend verification (Step 2)",
                            },
                            logger,
                        )
                        if not (book_res.get("ok") and book_res.get("db_verified")):
                            raise RuntimeError(f"Expected DB_VERIFIED booking receipt, got: {book_res}")
                        booking_id_1 = str(book_res["booking_id"])

                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "tool_result",
                            {"tool": "book_appointment", "output": book_res},
                            2,
                            logger,
                        )
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "state_change",
                            {"state": "DB_VERIFIED", "booking_id": booking_id_1},
                            2,
                            logger,
                        )
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "transcript",
                            {
                                "role": "assistant",
                                "text": (
                                    f"Done — your appointment is booked and database-verified (Ref: {booking_id_1}) "
                                    f"for {primary_slot['date_label']} at {primary_slot['time_label']}."
                                ),
                            },
                            2,
                            logger,
                        )
                        _pause_beat(
                            pause_sec,
                            f"Booking verified emerald state + Your Appointments updated ({booking_id_1})",
                            logger,
                        )

                        # ----------------------------------------------------------
                        # Step 3: Simulated SLOT_TAKEN recovery + TIMEOUT_UNKNOWN -> get_operation_status
                        # ----------------------------------------------------------
                        logger.log("--- Step 3: SLOT_TAKEN Race Recovery + TIMEOUT_UNKNOWN Reconciliation ---")
                        _emit_event(client, base_url, session_token, op_headers, "state_change", {"state": "LISTENING"}, 3, logger)
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "transcript",
                            {
                                "role": "user",
                                "text": "Can you also book another follow-up slot? Try that same slot or pick the next open one.",
                            },
                            3,
                            logger,
                        )

                        race_res = await _call_mcp_tool(
                            mcp_session,
                            "book_appointment",
                            {
                                "slot_id": primary_slot["slot_id"],
                                "confirmed": True,
                                "idempotency_key": f"mock-race-{run_id}",
                                "notes": "Simulated slot race condition check",
                            },
                            logger,
                        )
                        if race_res.get("error") != "SLOT_TAKEN" or not race_res.get("alternatives"):
                            raise RuntimeError(f"Expected SLOT_TAKEN + alternatives, got: {race_res}")
                        alt_slot = race_res["alternatives"][0]

                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "tool_result",
                            {"tool": "book_appointment", "output": race_res},
                            3,
                            logger,
                        )
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "state_change",
                            {"state": "THINKING", "error": "SLOT_TAKEN"},
                            3,
                            logger,
                        )
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "transcript",
                            {
                                "role": "assistant",
                                "text": (
                                    f"That slot is already taken. I found an open alternative: {alt_slot['doctor_name']} "
                                    f"on {alt_slot['date_label']} at {alt_slot['time_label']}. Securing it now."
                                ),
                            },
                            3,
                            logger,
                        )
                        _pause_beat(pause_sec, "Recovery animation: SLOT_TAKEN -> Finding alternatives", logger)

                        # Trigger simulated TIMEOUT_UNKNOWN after DB commit, then reconcile idempotently
                        _set_chaos(client, base_url, op_headers, logger, force_timeout_after_commit=True)
                        recon_key = f"mock-recon-{run_id}"
                        timeout_res = await _call_mcp_tool(
                            mcp_session,
                            "book_appointment",
                            {
                                "slot_id": alt_slot["slot_id"],
                                "confirmed": True,
                                "idempotency_key": recon_key,
                                "notes": "Zero-token timeout reconciliation test (Step 3)",
                            },
                            logger,
                        )
                        if timeout_res.get("error") != "TIMEOUT_UNKNOWN":
                            raise RuntimeError(f"Expected TIMEOUT_UNKNOWN from chaos hook, got: {timeout_res}")

                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "tool_result",
                            {"tool": "book_appointment", "output": timeout_res},
                            3,
                            logger,
                        )
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "state_change",
                            {"state": "UNKNOWN", "idempotency_key": recon_key},
                            3,
                            logger,
                        )
                        _pause_beat(pause_sec, "Recovery animation: TIMEOUT_UNKNOWN -> Verifying status", logger)

                        # Disarm chaos toggles before reconciling cleanly
                        _set_chaos(client, base_url, op_headers, logger)
                        recon_res = await _call_mcp_tool(
                            mcp_session,
                            "get_operation_status",
                            {"idempotency_key": recon_key},
                            logger,
                        )
                        if not (recon_res.get("reconciled") and recon_res.get("committed") and recon_res.get("db_verified")):
                            raise RuntimeError(f"Reconciliation did not verify commit: {recon_res}")
                        booking_id_2 = str(recon_res["booking_id"])

                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "tool_result",
                            {"tool": "get_operation_status", "output": recon_res},
                            3,
                            logger,
                        )
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "state_change",
                            {"state": "DB_VERIFIED", "reconciled": True, "booking_id": booking_id_2},
                            3,
                            logger,
                        )
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "transcript",
                            {
                                "role": "assistant",
                                "text": (
                                    f"Reconciliation complete — confirmed with the clinic database that your alternative booking "
                                    f"{booking_id_2} ({alt_slot['date_label']} at {alt_slot['time_label']}) was saved without duplicates."
                                ),
                            },
                            3,
                            logger,
                        )
                        _pause_beat(
                            pause_sec,
                            f"Reconciliation verified emerald state ({booking_id_2})",
                            logger,
                        )

            # Record zero-token usage telemetry for the simulated session
            usage_resp = client.post(
                f"{base_url}/api/internal/session/{session_token}/usage",
                headers=op_headers,
                json={
                    "stt_seconds": 0.0,
                    "tts_chars": 0,
                    "llm_input_tokens": 0,
                    "llm_cached_tokens": 0,
                    "llm_output_tokens": 0,
                    "total_cost_usd": 0.0,
                    "p50_latency_ms": 145.0,
                    "p95_latency_ms": 180.0,
                    "resolved": 1,
                    "resolution_type": "ZERO_TOKEN_SIM",
                    "status": "RESOLVED",
                },
            )
            logger.log(f"TELEMETRY POST usage -> HTTP {usage_resp.status_code}")

            # ------------------------------------------------------------------
            # Final API + Direct SQLite DB Receipt Verification
            # ------------------------------------------------------------------
            logger.log("--- Final Audit: API & SQLite Receipt Verification ---")
            sess_snap = _verify_endpoint(client, f"{base_url}/api/session/{session_token}", logger).json()
            overview_after = _verify_endpoint(client, f"{base_url}/api/overview", logger).json()

            db_path = get_db_path()
            ro_conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            ro_conn.row_factory = sqlite3.Row
            try:
                rows = ro_conn.execute(
                    """
                    SELECT a.id, a.patient_id, a.slot_id, a.status, d.name AS doctor_name, s.date_label, s.time_label, a.created_at
                    FROM appointments a
                    JOIN doctors d ON d.id = a.doctor_id
                    JOIN slots s ON s.id = a.slot_id
                    WHERE a.id IN (?, ?)
                    ORDER BY a.created_at ASC
                    """,
                    (booking_id_1, booking_id_2),
                ).fetchall()
                dup_check_1 = ro_conn.execute(
                    "SELECT COUNT(*) AS cnt FROM appointments WHERE slot_id = ? AND status = 'BOOKED'",
                    (primary_slot["slot_id"],),
                ).fetchone()["cnt"]
                dup_check_2 = ro_conn.execute(
                    "SELECT COUNT(*) AS cnt FROM appointments WHERE slot_id = ? AND status = 'BOOKED'",
                    (alt_slot["slot_id"],),
                ).fetchone()["cnt"]
                event_rows = ro_conn.execute(
                    "SELECT event_type, COUNT(*) AS cnt FROM call_events WHERE session_token = ? GROUP BY event_type ORDER BY event_type",
                    (session_token,),
                ).fetchall()
            finally:
                ro_conn.close()

            if len(rows) != 2 or dup_check_1 != 1 or dup_check_2 != 1:
                raise RuntimeError(
                    f"SQLite receipt verification failed: rows={len(rows)}, dup1={dup_check_1}, dup2={dup_check_2}"
                )

            for r in rows:
                logger.log(f"SQLITE RECEIPT: {dict(r)}")
            logger.log(f"SQLITE DUPLICATE CHECK: primary_slot_count={dup_check_1}, alt_slot_count={dup_check_2}")
            logger.log(
                "SQLITE EVENT COUNTS: "
                + json.dumps({r["event_type"]: r["cnt"] for r in event_rows}, ensure_ascii=False)
            )
            logger.log(
                f"API OVERVIEW: active_session_token={overview_after.get('active_session_token')} "
                f"chaos={overview_after.get('chaos')} session_events={len(sess_snap.get('events', []))} "
                f"prior_appointments={len(overview_before.get('appointments', []))} "
                f"current_appointments={len(overview_after.get('appointments', []))}"
            )
            logger.log("ZERO_TOKEN_VERIFICATION: external_tokens_used=0 (gemini=0, deepgram=0, sarvam=0, livekit=0)")
            logger.log("=== VeriDesk Zero-Token Live UI & SQLite Simulation PASSED ===")
    finally:
        logger.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Zero-token live frontend & backend simulation.")
    parser.add_argument("--pause", type=float, default=2.0, help="Seconds to pause between visible UI beats (default: 2.0).")
    parser.add_argument("--backend-url", default="http://127.0.0.1:8000", help="Backend FastAPI base URL.")
    parser.add_argument("--frontend-url", default="http://127.0.0.1:5173", help="Frontend Vite base URL.")
    parser.add_argument("--log-file", default="logs/frontend_mock_test.log", help="Log output path.")
    parser.add_argument("--reset", action="store_true", help="Call POST /api/demo/reset before simulating.")
    args = parser.parse_args()
    asyncio.run(run_simulation(args))


if __name__ == "__main__":
    main()
