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


def _emit_streaming_transcript(
    client: httpx.Client,
    base_url: str,
    session_token: str,
    op_headers: dict[str, str],
    *,
    role: str,
    segment_id: str,
    language: str,
    chunks: list[str],
    turn_id: int,
    pause_sec: float,
    logger: DualLogger,
) -> None:
    """Simulate real-time interim (`final: False`) -> locked (`final: True`) transcript stream."""
    _emit_event(
        client,
        base_url,
        session_token,
        op_headers,
        "language_detected",
        {"language": language, "source": "simulation"},
        turn_id,
        logger,
    )
    chunk_delay = min(0.18, pause_sec * 0.12) if pause_sec > 0 else 0.0
    total = len(chunks)
    for idx, text in enumerate(chunks):
        is_final = idx == total - 1
        _emit_event(
            client,
            base_url,
            session_token,
            op_headers,
            "transcript",
            {
                "role": role,
                "text": text,
                "segment_id": segment_id,
                "final": is_final,
                "language": language,
            },
            turn_id,
            logger,
        )
        if not is_final and chunk_delay > 0:
            time.sleep(chunk_delay)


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
            if overview_before.get("appointments"):
                raise RuntimeError(
                    f"Unverified /api/overview leaked patient appointments: {overview_before.get('appointments')}"
                )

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
            call_secret = str(start_data.get("call_secret") or "")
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
                            start_refreshed = start_resp.json()
                            session_token = str(start_refreshed["session_token"])
                            call_secret = str(start_refreshed.get("call_secret") or "")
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
                        # Step 1: Listening -> Thinking -> search_business_facts + transcript (English)
                        # ----------------------------------------------------------
                        logger.log("--- Step 1: Listening -> Thinking -> search_business_facts (Intro, Doctor & Fee · hinglish) ---")
                        _emit_event(client, base_url, session_token, op_headers, "state_change", {"state": "LISTENING"}, 1, logger)
                        _pause_beat(pause_sec, "ThinkingPill = Listening", logger)

                        _emit_streaming_transcript(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            role="user",
                            segment_id=f"seg-{run_id}-t1-u1",
                            language="hinglish",
                            chunks=[
                                "Hello, kis se baat ho rahi hai?",
                                "Hello, kis se baat ho rahi hai? Aur mujhe general checkup ke liye",
                                "Hello, kis se baat ho rahi hai? Aur mujhe general checkup ke liye kaunse doctor aur kitni fee hogi?",
                            ],
                            turn_id=1,
                            pause_sec=pause_sec,
                            logger=logger,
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
                        _emit_streaming_transcript(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            role="assistant",
                            segment_id=f"seg-{run_id}-t1-a1",
                            language="hinglish",
                            chunks=[
                                "Main Apex Care Clinic se VeriDesk bol rahi hoon!",
                                (
                                    "Main Apex Care Clinic se VeriDesk bol rahi hoon! General checkup ke liye "
                                    "Dr. Ananya Mehta (MD) available hain, aur unki consultation fee Rs. 500 hai."
                                ),
                            ],
                            turn_id=1,
                            pause_sec=pause_sec,
                            logger=logger,
                        )
                        _pause_beat(pause_sec, "Step 1 grounded clinic intro & fee delivered (hinglish)", logger)

                        # ----------------------------------------------------------
                        # Step 2: Mid-Call Switch -> Hinglish / Hindi -> Verify PAT-101 -> DB_VERIFIED
                        # ----------------------------------------------------------
                        logger.log("--- Step 2: Verify PAT-101 (Hinglish/Hindi switch) -> book_appointment -> DB_VERIFIED ---")
                        _emit_event(client, base_url, session_token, op_headers, "state_change", {"state": "LISTENING"}, 2, logger)
                        _emit_streaming_transcript(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            role="user",
                            segment_id=f"seg-{run_id}-t2-u1",
                            language="hinglish",
                            chunks=[
                                "Aarav Kulkarni,",
                                "Aarav Kulkarni, phone 9820111222, PIN 1234 —",
                                "Aarav Kulkarni, phone 9820111222, PIN 1234 — mujhe Dr. Mehta ka next slot book karna hai.",
                            ],
                            turn_id=2,
                            pause_sec=pause_sec,
                            logger=logger,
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
                            {"service_or_doctor": "Dr. Mehta", "date_hint": "kal"},
                            logger,
                        )
                        open_slots = slots_res.get("slots", [])
                        if not open_slots:
                            raise RuntimeError("No open Dr. Mehta kal slots available to propose.")
                        kal_slot = open_slots[0]
                        primary_slot = kal_slot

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
                        _pause_beat(pause_sec, "Awaiting caller confirmation before mind-change", logger)

                        _emit_streaming_transcript(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            role="user",
                            segment_id=f"seg-{run_id}-t2-u-ruk",
                            language="hinglish",
                            chunks=[
                                "Haan book kar do...",
                                "Haan book kar do... arre nahi ruk ruk, aaj aur kal busy hoon, parso ka book kar do.",
                            ],
                            turn_id=2,
                            pause_sec=pause_sec,
                            logger=logger,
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
                        parso_res = await _call_mcp_tool(
                            mcp_session,
                            "list_available_slots",
                            {"service_or_doctor": "Dr. Mehta", "date_hint": "parso"},
                            logger,
                        )
                        parso_slots = parso_res.get("slots", [])
                        if not parso_slots:
                            raise RuntimeError("No open Dr. Mehta parso slots available after mind-change.")
                        if parso_slots[0]["slot_id"] == kal_slot["slot_id"]:
                            raise RuntimeError("parso resolution returned the same slot as kal.")
                        primary_slot = parso_slots[0]
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "tool_result",
                            {"tool": "list_available_slots", **parso_res},
                            2,
                            logger,
                        )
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
                                "language": "hinglish",
                                "text": (
                                    f"Bilkul, kal ka slot skip kar diya. Parso {primary_slot['date_label']} ko "
                                    f"{primary_slot['time_label']} par {primary_slot['doctor_name']} available hain "
                                    f"(Rs. {primary_slot['fee_inr']}). Confirm kar doon?"
                                ),
                            },
                            2,
                            logger,
                        )
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "transcript",
                            {"role": "user", "language": "hinglish", "text": "Haan, parso wala slot confirm kar do."},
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
                        _emit_streaming_transcript(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            role="assistant",
                            segment_id=f"seg-{run_id}-t2-a1",
                            language="hi",
                            chunks=[
                                f"बिल्कुल Aarav जी — आपकी अपॉइंटमेंट बुक और डेटाबेस-वेरिफाइड हो गई है (Ref: {booking_id_1}),",
                                (
                                    f"बिल्कुल Aarav जी — आपकी अपॉइंटमेंट बुक और डेटाबेस-वेरिफाइड हो गई है (Ref: {booking_id_1}), "
                                    f"{primary_slot['date_label']} को {primary_slot['time_label']} पर।"
                                ),
                            ],
                            turn_id=2,
                            pause_sec=pause_sec,
                            logger=logger,
                        )
                        _pause_beat(
                            pause_sec,
                            f"Booking verified emerald state + Hindi transcript verified ({booking_id_1})",
                            logger,
                        )

                        # ----------------------------------------------------------
                        # Step 3: Mid-Call Switch -> Marathi -> SLOT_TAKEN recovery + TIMEOUT_UNKNOWN -> get_operation_status
                        # ----------------------------------------------------------
                        logger.log("--- Step 3: Marathi switch + SLOT_TAKEN Race Recovery + TIMEOUT_UNKNOWN Reconciliation ---")
                        _emit_event(client, base_url, session_token, op_headers, "state_change", {"state": "LISTENING"}, 3, logger)
                        _emit_streaming_transcript(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            role="user",
                            segment_id=f"seg-{run_id}-t3-u1",
                            language="mr",
                            chunks=[
                                "कृपया माझ्यासाठी",
                                "कृपया माझ्यासाठी Dr. Mehta सोबत अजून",
                                "कृपया माझ्यासाठी Dr. Mehta सोबत अजून एक फॉलो-अप स्लॉट बुक करा.",
                            ],
                            turn_id=3,
                            pause_sec=pause_sec,
                            logger=logger,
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
                            "language_detected",
                            {"language": "mr", "source": "simulation"},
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
                                "segment_id": f"seg-{run_id}-t3-a1",
                                "final": True,
                                "language": "mr",
                                "text": (
                                    f"तो स्लॉट आधीच बुक झाला आहे. मी दुसरा उपलब्ध पर्याय शोधला आहे: {alt_slot['doctor_name']}, "
                                    f"{alt_slot['date_label']} रोजी {alt_slot['time_label']} वाजता. आता सुरक्षित करत आहे."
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
                        _emit_streaming_transcript(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            role="assistant",
                            segment_id=f"seg-{run_id}-t3-a2",
                            language="mr",
                            chunks=[
                                "डेटाबेस पडताळणी पूर्ण झाली आहे —",
                                (
                                    f"डेटाबेस पडताळणी पूर्ण झाली आहे — तुमची पर्यायी अपॉइंटमेंट {booking_id_2} "
                                    f"({alt_slot['date_label']} रोजी {alt_slot['time_label']}) कोणतीही डुप्लिकेट न होता जतन केली गेली आहे."
                                ),
                            ],
                            turn_id=3,
                            pause_sec=pause_sec,
                            logger=logger,
                        )
                        _pause_beat(
                            pause_sec,
                            f"Reconciliation verified emerald state ({booking_id_2})",
                            logger,
                        )

                        # ----------------------------------------------------------
                        # Step 4: Cancel booking_id_2 -> DB_VERIFIED + CANCELLED in UI & SQLite
                        # ----------------------------------------------------------
                        logger.log(f"--- Step 4: Cancel Appointment ({booking_id_2}) -> LIVE CANCELLED Sync ---")
                        _emit_event(client, base_url, session_token, op_headers, "state_change", {"state": "LISTENING"}, 4, logger)
                        _emit_streaming_transcript(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            role="user",
                            segment_id=f"seg-{run_id}-t4-u1",
                            language="en",
                            chunks=[
                                "Please cancel my follow-up appointment",
                                f"Please cancel my follow-up appointment {booking_id_2}.",
                            ],
                            turn_id=4,
                            pause_sec=pause_sec,
                            logger=logger,
                        )
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "state_change",
                            {"state": "THINKING", "tool": "cancel_appointment"},
                            4,
                            logger,
                        )
                        cancel_res = await _call_mcp_tool(
                            mcp_session,
                            "cancel_appointment",
                            {
                                "appointment_id": booking_id_2,
                                "confirmed": True,
                                "idempotency_key": f"mock-cancel-{run_id}",
                            },
                            logger,
                        )
                        if not (cancel_res.get("ok") and cancel_res.get("db_verified") and cancel_res.get("status") == "CANCELLED"):
                            raise RuntimeError(f"Expected confirmed cancellation for {booking_id_2}, got {cancel_res}")
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "tool_result",
                            {"tool": "cancel_appointment", **cancel_res},
                            4,
                            logger,
                        )
                        _emit_event(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            "state_change",
                            {
                                "state": "DB_VERIFIED",
                                "tool": "cancel_appointment",
                                "operation": "cancel",
                                "booking_id": booking_id_2,
                            },
                            4,
                            logger,
                        )
                        _emit_event(client, base_url, session_token, op_headers, "state_change", {"state": "SPEAKING"}, 4, logger)
                        _emit_streaming_transcript(
                            client,
                            base_url,
                            session_token,
                            op_headers,
                            role="assistant",
                            segment_id=f"seg-{run_id}-t4-a1",
                            language="en",
                            chunks=[
                                f"Your appointment {booking_id_2} has been cancelled and the slot is released."
                            ],
                            turn_id=4,
                            pause_sec=pause_sec,
                            logger=logger,
                        )
                        overview_resp = client.get(
                            f"{base_url}/api/overview",
                            params={"session_token": session_token},
                            headers={"X-Call-Secret": call_secret},
                            timeout=10.0,
                        )
                        if overview_resp.status_code != 200:
                            raise RuntimeError(f"/api/overview returned {overview_resp.status_code}")
                        overview_appts = overview_resp.json().get("appointments", [])
                        cancelled_item = next((a for a in overview_appts if a.get("id") == booking_id_2), None)
                        if not cancelled_item or cancelled_item.get("status") != "CANCELLED":
                            raise RuntimeError(f"/api/overview missing CANCELLED status for {booking_id_2}: {cancelled_item}")
                        _pause_beat(pause_sec, f"Step 4 cancellation synced ({booking_id_2} = CANCELLED)", logger)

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
                    "p50_latency_ms": None,
                    "p95_latency_ms": None,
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
            overview_after = client.get(
                f"{base_url}/api/overview",
                params={"session_token": session_token},
                headers={"X-Call-Secret": call_secret},
                timeout=10.0,
            ).json()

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
                kal_slot_status = ro_conn.execute(
                    "SELECT status FROM slots WHERE id = ?",
                    (kal_slot["slot_id"],),
                ).fetchone()["status"]
                cancelled_check_2 = ro_conn.execute(
                    "SELECT status FROM appointments WHERE id = ?",
                    (booking_id_2,),
                ).fetchone()["status"]
                event_rows = ro_conn.execute(
                    "SELECT event_type, COUNT(*) AS cnt FROM call_events WHERE session_token = ? GROUP BY event_type ORDER BY event_type",
                    (session_token,),
                ).fetchall()
            finally:
                ro_conn.close()

            if (
                len(rows) != 2
                or dup_check_1 != 1
                or dup_check_2 != 0
                or kal_slot_status != "OPEN"
                or cancelled_check_2 != "CANCELLED"
            ):
                raise RuntimeError(
                    f"SQLite receipt verification failed: rows={len(rows)}, dup1={dup_check_1}, "
                    f"dup2={dup_check_2}, kal={kal_slot_status}, cancel2={cancelled_check_2}"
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
