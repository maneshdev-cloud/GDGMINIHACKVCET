"""FastAPI backend, mounted MCP 2.x Streamable HTTP server (/mcp), and LiveKit room/operator APIs."""

from __future__ import annotations

import json
import math
import os
import secrets
import threading
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Annotated, Any, Literal

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from livekit import api as lk_api
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field
from starlette.routing import Route

from agent.providers import get_provider_status
from backend.analyzer import (
    approve_proposal,
    generate_improvement_proposals,
    rollback_proposal,
    summarize_ticket_counts,
    validate_proposal,
)
from backend.db import db_lock, immediate_tx, init_db, log_call_event, now_ist_iso, reset_db_in_place
from backend.services import ChaosState, ClinicService

load_dotenv()

_mcp_session_token: ContextVar[str] = ContextVar("veridesk_mcp_session_token", default="demo-session")

conn = init_db()
chaos_state = ChaosState()
clinic = ClinicService(conn, chaos_state)

mcp = MCPServer("VeriDesk Clinic MCP")


def _active_session_token() -> str:
    return _mcp_session_token.get()


# ----------------------------------------------------------------------
# Narrow, Typed MCP Tools (Server-Scoped Identity; Zero Raw SQL)
# ----------------------------------------------------------------------
@mcp.tool()
def search_business_facts(
    query: Annotated[str, Field(min_length=1, max_length=300)],
) -> dict[str, Any]:
    """Search approved Apex Care Clinic facts (hours, fees, prep, policies, address). Returns matched=False if unsupported."""
    return clinic.search_business_facts(query=query, session_token=_active_session_token())


@mcp.tool()
def check_patient_by_phone(
    phone: Annotated[str, Field(min_length=7, max_length=24)],
) -> dict[str, Any]:
    """Check whether a caller's phone number is already registered without revealing private details before PIN check."""
    return clinic.check_patient_by_phone(phone=phone, session_token=_active_session_token())


@mcp.tool()
def verify_caller(
    phone: Annotated[str, Field(min_length=7, max_length=24)],
    pin: Annotated[str, Field(min_length=4, max_length=8)],
) -> dict[str, Any]:
    """Verify an existing caller's identity using their 10-digit registered phone number and 4-digit PIN."""
    return clinic.verify_caller(session_token=_active_session_token(), phone=phone, pin=pin)


@mcp.tool()
def register_patient(
    name: Annotated[str, Field(min_length=2, max_length=80)],
    phone: Annotated[str, Field(min_length=7, max_length=24)],
    pin: Annotated[str, Field(min_length=4, max_length=8)],
) -> dict[str, Any]:
    """Register a new patient with full name, 10-digit phone, and 4-digit PIN (hashed with PBKDF2-SHA256) and verify this session."""
    return clinic.register_patient(
        session_token=_active_session_token(),
        name=name,
        phone=phone,
        pin=pin,
    )


@mcp.tool()
def list_doctors() -> dict[str, Any]:
    """List the clinic's doctors with role_type (General Physician MD vs Specialist), qualifications, fees, and open slot counts."""
    return {"doctors": clinic.list_public_doctors()}


@mcp.tool()
def list_available_slots(
    service_or_doctor: Annotated[str, Field(max_length=120)] = "",
    date_hint: Annotated[str, Field(max_length=64)] = "",
) -> dict[str, Any]:
    """List open appointment slots with opaque server-issued slot_id values and local Asia/Kolkata date/time labels."""
    return clinic.list_available_slots(service_or_doctor=service_or_doctor, date_hint=date_hint)


@mcp.tool()
def list_my_appointments() -> dict[str, Any]:
    """List booked appointments belonging strictly to the verified caller for this call session."""
    return clinic.list_my_appointments(session_token=_active_session_token())


@mcp.tool()
def book_appointment(
    slot_id: Annotated[str, Field(min_length=3, max_length=64)],
    confirmed: bool,
    idempotency_key: Annotated[str, Field(min_length=3, max_length=96)],
    notes: Annotated[str, Field(max_length=300)] = "",
) -> dict[str, Any]:
    """Commit a new appointment for an opaque slot_id after verifying identity and reading back details for explicit confirmation."""
    return clinic.book_appointment(
        session_token=_active_session_token(),
        slot_id=slot_id,
        confirmed=confirmed,
        idempotency_key=idempotency_key,
        notes=notes,
    )


@mcp.tool()
def reschedule_appointment(
    appointment_id: Annotated[str, Field(min_length=3, max_length=64)],
    new_slot_id: Annotated[str, Field(min_length=3, max_length=64)],
    confirmed: bool,
    idempotency_key: Annotated[str, Field(min_length=3, max_length=96)],
) -> dict[str, Any]:
    """Atomically reschedule an existing verified appointment to new_slot_id. Preserves original booking if new_slot_id fails."""
    return clinic.reschedule_appointment(
        session_token=_active_session_token(),
        appointment_id=appointment_id,
        new_slot_id=new_slot_id,
        confirmed=confirmed,
        idempotency_key=idempotency_key,
    )


@mcp.tool()
def cancel_appointment(
    appointment_id: Annotated[str, Field(min_length=3, max_length=64)],
    confirmed: bool,
    idempotency_key: Annotated[str, Field(min_length=3, max_length=96)],
) -> dict[str, Any]:
    """Cancel a verified caller's appointment after explicit confirmation."""
    return clinic.cancel_appointment(
        session_token=_active_session_token(),
        appointment_id=appointment_id,
        confirmed=confirmed,
        idempotency_key=idempotency_key,
    )


@mcp.tool()
def get_operation_status(
    idempotency_key: Annotated[str, Field(min_length=3, max_length=96)],
) -> dict[str, Any]:
    """Reconcile an UNKNOWN timeout outcome by checking whether a previous mutation committed to SQLite."""
    return clinic.get_operation_status(
        session_token=_active_session_token(),
        idempotency_key=idempotency_key,
    )


@mcp.tool()
def create_handoff_ticket(
    reason: Annotated[str, Field(min_length=2, max_length=200)],
    intent: Annotated[str, Field(min_length=2, max_length=100)],
    summary_points: Annotated[list[str], Field(max_length=6)],
    preferred_doctor: Annotated[str, Field(max_length=80)] = "",
    caller_phone: Annotated[str, Field(max_length=24)] = "",
    preferred_date: Annotated[str, Field(max_length=64)] = "",
) -> dict[str, Any]:
    """Escalate to a human coordinator or log a priority specialist waitlist callback ticket in SQLite."""
    return clinic.create_handoff_ticket(
        session_token=_active_session_token(),
        reason=reason,
        intent=intent,
        summary_points=[str(pt)[:180] for pt in summary_points[:5]],
        preferred_doctor=preferred_doctor,
        caller_phone=caller_phone,
        preferred_date=preferred_date,
    )


# ----------------------------------------------------------------------
# Streamable HTTP MCP Mounting (Zero 307 Redirect + Call-Scoped Auth Header)
# ----------------------------------------------------------------------
mcp_starlette = mcp.streamable_http_app(
    streamable_http_path="/mcp",
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


class _MCPBridgeASGI:
    """ASGI adapter that enforces and binds the call-scoped Bearer token before dispatching to MCP."""

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
        auth = headers.get("authorization", "")
        token = auth.split(" ", 1)[1].strip() if auth.lower().startswith("bearer ") else ""
        if not token or len(token) > 128 or any(ch.isspace() for ch in token):
            resp = JSONResponse({"error": "Authorization Bearer session_token required"}, status_code=401)
            await resp(scope, receive, send)
            return
        ctx_tok = _mcp_session_token.set(token)
        try:
            normalized_scope = dict(scope)
            normalized_scope["path"] = "/mcp"
            await mcp_starlette(normalized_scope, receive, send)
        finally:
            _mcp_session_token.reset(ctx_tok)


def _allowed_origins() -> list[str]:
    raw = os.getenv(
        "ALLOWED_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000,http://127.0.0.1:8000",
    )
    return [o.strip() for o in raw.split(",") if o.strip()] or ["http://localhost:5173"]


def _expected_operator_key() -> str:
    return os.getenv("OPERATOR_KEY", "veridesk-op-demo").strip() or "veridesk-op-demo"


def require_operator_key(
    x_operator_key: str | None = Header(default=None, alias="X-Operator-Key"),
) -> None:
    """Protect mutating operator, chaos, handoff, self-improve, and internal routes."""
    expected = _expected_operator_key()
    if not x_operator_key or not secrets.compare_digest(x_operator_key, expected):
        raise HTTPException(status_code=401, detail="Operator authentication required (X-Operator-Key).")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    async with mcp.session_manager.run():
        yield


MAX_REQUEST_BODY_BYTES = 1_048_576  # 1 MB hard payload cap
RATE_WINDOW_SEC = 60.0
RATE_LIMIT_DOCTOR_LOGIN = 5
RATE_LIMIT_STRICT = 20
RATE_LIMIT_STANDARD = 60
_INTERNAL_PREFIX = "/api/internal/"
_POLL_PREFIXES = ("/api/overview", "/api/appointments", "/api/session/", "/api/doctors/public")
RATE_LIMIT_INTERNAL = 240
RATE_LIMIT_POLL = 360
_STRICT_PREFIXES = (
    "/api/call/start",
    "/api/token",
    "/api/patient",
    "/api/chaos",
    "/api/operator",
    "/api/handoff",
    "/api/improvements",
    "/api/demo",
    "/api/admin/doctor/login",
)

_rate_lock = threading.Lock()
_rate_buckets: dict[tuple[str, str], deque[float]] = {}


def _rate_limiting_enabled() -> bool:
    override = os.getenv("VERIDESK_RATE_LIMIT_ENABLED", "").strip().lower()
    if override in ("1", "true", "yes", "on"):
        return True
    if override in ("0", "false", "no", "off"):
        return False
    return "PYTEST_CURRENT_TEST" not in os.environ


def reset_rate_limiter() -> None:
    """Clear in-memory sliding-window buckets (primarily for deterministic testing)."""
    with _rate_lock:
        _rate_buckets.clear()


class _PayloadTooLargeError(Exception):
    """Raised when streamed request body chunks exceed MAX_REQUEST_BODY_BYTES."""


class TrafficGuardMiddleware:
    """Pure ASGI sliding-window per-IP rate limiter + 1 MB request size guard."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or scope.get("method") == "OPTIONS":
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
        raw_cl = headers.get("content-length")
        if raw_cl is not None:
            try:
                if int(raw_cl) > MAX_REQUEST_BODY_BYTES:
                    resp = JSONResponse({"detail": "Request payload too large (max 1 MB)."}, status_code=413)
                    await resp(scope, receive, send)
                    return
            except ValueError:
                pass

        path = scope.get("path", "")
        method = scope.get("method", "GET")
        if _rate_limiting_enabled():
            if path.startswith("/api/admin/doctor/login"):
                bucket, limit = "doctor_login", RATE_LIMIT_DOCTOR_LOGIN
            elif path.startswith(_INTERNAL_PREFIX):
                bucket, limit = "internal", RATE_LIMIT_INTERNAL
            elif path.startswith(_STRICT_PREFIXES):
                bucket, limit = "strict", RATE_LIMIT_STRICT
            elif method == "GET" and path.startswith(_POLL_PREFIXES):
                bucket, limit = "poll", RATE_LIMIT_POLL
            elif path.startswith(("/mcp", "/api/")):
                bucket, limit = "standard", RATE_LIMIT_STANDARD
            else:
                bucket, limit = "", 0

            if limit > 0:
                client = scope.get("client")
                client_ip = client[0] if client and len(client) > 0 else "unknown"
                now = time.monotonic()
                cutoff = now - RATE_WINDOW_SEC
                with _rate_lock:
                    dq = _rate_buckets.get((client_ip, bucket))
                    if dq is None:
                        if len(_rate_buckets) >= 2048:
                            stale_keys = [k for k, q in _rate_buckets.items() if not q or q[-1] <= cutoff]
                            for sk in stale_keys:
                                _rate_buckets.pop(sk, None)
                        dq = deque()
                        _rate_buckets[(client_ip, bucket)] = dq
                    while dq and dq[0] <= cutoff:
                        dq.popleft()
                    if len(dq) >= limit:
                        retry_after = max(1, int(math.ceil(RATE_WINDOW_SEC - (now - dq[0]))))
                        resp = JSONResponse(
                            {"detail": "Too many requests. Please slow down and try again."},
                            status_code=429,
                            headers={"Retry-After": str(retry_after)},
                        )
                        await resp(scope, receive, send)
                        return
                    dq.append(now)

        total_bytes = 0
        response_started = False

        async def guarded_receive() -> dict[str, Any]:
            nonlocal total_bytes
            msg = await receive()
            if msg.get("type") == "http.request":
                total_bytes += len(msg.get("body", b""))
                if total_bytes > MAX_REQUEST_BODY_BYTES:
                    raise _PayloadTooLargeError()
            return msg

        async def tracked_send(msg: dict[str, Any]) -> None:
            nonlocal response_started
            if msg.get("type") == "http.response.start":
                response_started = True
            await send(msg)

        try:
            await self.app(scope, guarded_receive, tracked_send)
        except _PayloadTooLargeError:
            if not response_started:
                resp = JSONResponse({"detail": "Request payload too large (max 1 MB)."}, status_code=413)
                await resp(scope, receive, send)


app = FastAPI(title="VeriDesk Backend & MCP", lifespan=lifespan)
app.add_middleware(TrafficGuardMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins(),
    allow_methods=["GET", "POST", "PUT", "PATCH", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Operator-Key", "X-Call-Secret", "X-Doctor-Token"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next: Any) -> Any:
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "connect-src 'self' ws: wss: https://*.livekit.cloud https://*.livekit.io; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        "script-src 'self'; "
        "img-src 'self' data:; "
        "object-src 'none'; "
        "frame-ancestors 'none'",
    )
    return response


@app.exception_handler(Exception)
async def _unhandled_exception_handler(_request: Request, _exc: Exception) -> JSONResponse:
    """Return sanitized JSON 500 without leaking tracebacks or internal state."""
    return JSONResponse(
        {"detail": "An unexpected clinic server error occurred. Please try again."},
        status_code=500,
    )


# Register both /mcp and /mcp/ directly to avoid Starlette Mount 307 redirects
_mcp_bridge = _MCPBridgeASGI()
app.router.routes.append(Route("/mcp", endpoint=_mcp_bridge, methods=["GET", "POST", "DELETE"]))
app.router.routes.append(Route("/mcp/", endpoint=_mcp_bridge, methods=["GET", "POST", "DELETE"]))


# ----------------------------------------------------------------------
# Pydantic Request Models (Strict Bounds)
# ----------------------------------------------------------------------
class ChaosUpdate(BaseModel):
    force_slot_race: bool = False
    force_timeout_after_commit: bool = False
    operator_offline: bool = False


class PatientPinResetRequest(BaseModel):
    new_pin: str = Field(..., min_length=4, max_length=8)
    session_token: str | None = Field(default=None, max_length=128)
    call_secret: str | None = Field(default=None, max_length=128)
    patient_id: str | None = Field(default=None, max_length=32)
    phone: str | None = Field(default=None, max_length=24)
    current_pin: str | None = Field(default=None, max_length=8)


class EventIngest(BaseModel):
    event_type: str = Field(..., min_length=1, max_length=64)
    payload: dict[str, Any] = Field(default_factory=dict)
    turn_id: int = Field(default=0, ge=0, le=10000)


class UsageIngest(BaseModel):
    stt_seconds: float = Field(default=0.0, ge=0.0, le=86400.0)
    tts_chars: int = Field(default=0, ge=0, le=5_000_000)
    llm_input_tokens: int = Field(default=0, ge=0, le=10_000_000)
    llm_cached_tokens: int = Field(default=0, ge=0, le=10_000_000)
    llm_output_tokens: int = Field(default=0, ge=0, le=5_000_000)
    total_cost_usd: float = Field(default=0.0, ge=0.0, le=1000.0)
    p50_latency_ms: float | None = Field(default=None, ge=0.0, le=120_000.0)
    p95_latency_ms: float | None = Field(default=None, ge=0.0, le=120_000.0)
    resolved: int = Field(default=1, ge=0, le=1)
    resolution_type: str = Field(default="AUTO_RESOLVED", min_length=1, max_length=64)
    status: str = Field(default="RESOLVED", min_length=1, max_length=32)
    final: bool = True


class DoctorLoginRequest(BaseModel):
    doctor_id: str = Field(..., min_length=3, max_length=32)
    password: str = Field(..., min_length=1, max_length=128)


class SlotAvailabilityItem(BaseModel):
    slot_id: str = Field(..., min_length=3, max_length=64)
    status: Literal["OPEN", "BLOCKED"]


class DoctorProfileUpdateRequest(BaseModel):
    qualification: str | None = Field(default=None, min_length=2, max_length=120)
    license_number: str | None = Field(default=None, min_length=3, max_length=64)
    license_valid_until: str | None = Field(default=None, min_length=10, max_length=16)
    bio_short: str | None = Field(default=None, min_length=4, max_length=240)
    fee_inr: int | None = Field(default=None, ge=0, le=50000)
    default_service: str | None = Field(default=None, min_length=2, max_length=80)
    slot_updates: list[SlotAvailabilityItem] | None = Field(default=None, max_length=48)


class TicketStatusUpdateRequest(BaseModel):
    status: Literal["PENDING", "RESOLVED"]


class SessionInputRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=400)
    doctor_id: str | None = Field(default=None, max_length=32)
    doctor_name: str | None = Field(default=None, max_length=120)
    call_secret: str | None = Field(default=None, max_length=128)
    selection_id: str | None = Field(default=None, max_length=96)


class FallbackTicketIngest(BaseModel):
    reason: str = Field(..., min_length=2, max_length=240)
    intent: str = Field(default="llm_fallback_callback", min_length=2, max_length=64)
    source: Literal["WAITLIST", "LLM_FALLBACK", "ESCALATION"] = "LLM_FALLBACK"
    preferred_doctor: str = Field(default="Dr. Ananya Mehta (MD)", max_length=80)
    caller_phone: str = Field(default="", max_length=24)
    summary_points: list[str] = Field(default_factory=list, max_length=6)


def require_doctor_token(
    x_doctor_token: str | None = Header(default=None, alias="X-Doctor-Token"),
) -> str:
    """Protect doctor admin dashboard, profile, and callback ticket endpoints."""
    doc_id = clinic.authenticate_doctor_token(x_doctor_token)
    if not doc_id:
        raise HTTPException(
            status_code=401,
            detail="Doctor authentication required. Please sign in to access the doctor admin panel.",
        )
    return doc_id


# ----------------------------------------------------------------------
# LiveKit Token Helpers
# ----------------------------------------------------------------------
def _livekit_env() -> tuple[str, str, str]:
    return (
        os.getenv("LIVEKIT_URL", "").strip(),
        os.getenv("LIVEKIT_API_KEY", "").strip(),
        os.getenv("LIVEKIT_API_SECRET", "").strip(),
    )


def _livekit_ready() -> bool:
    return bool(get_provider_status()["livekit_configured"])


def _mint_token(room_name: str, identity: str, name: str, dispatch_session_token: str | None = None) -> str:
    _, key, secret = _livekit_env()
    builder = (
        lk_api.AccessToken(key, secret)
        .with_identity(identity)
        .with_name(name)
        .with_grants(
            lk_api.VideoGrants(
                room_join=True,
                room=room_name,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=True,
            )
        )
    )
    if dispatch_session_token:
        agent_name = os.getenv("VERIDESK_AGENT_NAME", "veridesk-concierge")
        meta_payload: dict[str, Any] = {"session_token": dispatch_session_token}
        builder = builder.with_room_config(
            lk_api.RoomConfiguration(
                agents=[
                    lk_api.RoomAgentDispatch(
                        agent_name=agent_name,
                        metadata=json.dumps(meta_payload),
                    )
                ]
            )
        )
    return builder.to_jwt()


def _mint_call_token(
    room_name: str,
    identity: str,
    name: str,
    dispatch_session_token: str,
    *,
    standby: bool = False,
) -> str:
    _, key, secret = _livekit_env()
    agent_name = os.getenv("VERIDESK_AGENT_NAME", "veridesk-concierge")
    return (
        lk_api.AccessToken(key, secret)
        .with_identity(identity)
        .with_name(name)
        .with_grants(
            lk_api.VideoGrants(
                room_join=True,
                room=room_name,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=True,
            )
        )
        .with_room_config(
            lk_api.RoomConfiguration(
                agents=[
                    lk_api.RoomAgentDispatch(
                        agent_name=agent_name,
                        metadata=json.dumps(
                            {
                                "session_token": dispatch_session_token,
                                "standby": bool(standby),
                            }
                        ),
                    )
                ]
            )
        )
        .to_jwt()
    )


# ----------------------------------------------------------------------
# REST Endpoints for Web Console, Worker Telemetry & Operator
# ----------------------------------------------------------------------
@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        **get_provider_status(),
    }


@app.post("/api/call/start")
def start_call(dry_run: bool = False, standby: bool = False) -> dict[str, Any]:
    session_token = f"sess-{uuid.uuid4().hex[:10]}"
    room_name = f"veridesk-{uuid.uuid4().hex[:8]}"
    status = get_provider_status()
    if standby:
        clinic.prune_stale_standby_sessions()
    clinic.register_session(
        session_token=session_token,
        room_name=room_name,
        speech_provider=status["speech_provider"],
        llm_provider=status["llm_provider"],
        status="STANDBY" if standby else "ACTIVE",
    )
    call_secret = clinic.issue_call_secret(session_token, require_secret=not dry_run)
    url, _, _ = _livekit_env()
    if dry_run or not _livekit_ready():
        return {
            "session_token": session_token,
            "call_secret": call_secret,
            "room_name": room_name,
            "url": None,
            "token": None,
            "zero_token": dry_run,
            "standby": standby,
            "warning": (
                None
                if dry_run
                else "Set LIVEKIT_URL, LIVEKIT_API_KEY, and LIVEKIT_API_SECRET in .env to connect WebRTC audio."
            ),
        }

    token = _mint_call_token(
        room_name=room_name,
        identity=f"caller-{session_token[-6:]}",
        name="WebRTC Caller",
        dispatch_session_token=session_token,
        standby=standby,
    )
    return {
        "session_token": session_token,
        "call_secret": call_secret,
        "room_name": room_name,
        "url": url,
        "token": token,
        "standby": standby,
    }


@app.post("/api/call/{session_token}/activate")
def activate_call(
    session_token: str,
    x_operator_key: str | None = Header(default=None, alias="X-Operator-Key"),
    x_call_secret: str | None = Header(default=None, alias="X-Call-Secret"),
) -> dict[str, Any]:
    if not _authorize_session_read(session_token, x_operator_key, x_call_secret, strict_secret=True):
        raise HTTPException(status_code=401, detail="Active session capability required.")
    res = clinic.activate_session(session_token)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail="Session not found")
    return res


def _is_valid_operator_key(x_operator_key: str | None) -> bool:
    return bool(x_operator_key and secrets.compare_digest(x_operator_key, _expected_operator_key()))


def _authorize_session_read(
    session_token: str | None,
    x_operator_key: str | None,
    x_call_secret: str | None,
    *,
    strict_secret: bool = False,
) -> bool:
    """Verify caller holds session capability (or operator key) before reading session/patient data."""
    if not session_token:
        return False
    if _is_valid_operator_key(x_operator_key):
        return True
    if clinic.verify_call_secret(session_token, x_call_secret):
        return True
    if strict_secret and clinic.has_call_secret(session_token):
        return False
    return not clinic.is_private_session(session_token)


@app.get("/api/session/{session_token}")
def get_session(
    session_token: str,
    x_operator_key: str | None = Header(default=None, alias="X-Operator-Key"),
    x_call_secret: str | None = Header(default=None, alias="X-Call-Secret"),
) -> dict[str, Any]:
    if not _authorize_session_read(session_token, x_operator_key, x_call_secret):
        raise HTTPException(status_code=401, detail="Active session capability required.")
    with db_lock(conn):
        sess = conn.execute("SELECT * FROM call_sessions WHERE session_token = ?", (session_token,)).fetchone()
        if not sess:
            raise HTTPException(status_code=404, detail="Session not found")
        events = conn.execute(
            "SELECT id, ts_iso, turn_id, event_type, payload_json FROM call_events WHERE session_token = ? ORDER BY id ASC",
            (session_token,),
        ).fetchall()
    return {
        "session": dict(sess),
        "events": [
            {
                "id": e["id"],
                "ts_iso": e["ts_iso"],
                "turn_id": e["turn_id"],
                "event_type": e["event_type"],
                "payload": json.loads(e["payload_json"]),
            }
            for e in events
        ],
    }


def _scrub_handoff_summary(summary: dict[str, Any], is_operator: bool) -> dict[str, Any]:
    if is_operator:
        return summary
    out = dict(summary)
    out.pop("recent_tool_outcomes", None)
    raw_phone = out.pop("caller_phone", None)
    if isinstance(raw_phone, str) and len(raw_phone) >= 4:
        out["caller_phone_masked"] = f"******{raw_phone[-4:]}"
    return out


@app.get("/api/appointments")
def get_scoped_appointments(
    session_token: str | None = None,
    x_operator_key: str | None = Header(default=None, alias="X-Operator-Key"),
    x_call_secret: str | None = Header(default=None, alias="X-Call-Secret"),
) -> dict[str, Any]:
    """Return appointments strictly scoped to the verified caller of session_token."""
    if not session_token:
        raise HTTPException(status_code=401, detail="Verified call session required.")
    if not _authorize_session_read(session_token, x_operator_key, x_call_secret, strict_secret=True):
        raise HTTPException(status_code=401, detail="Active session capability required.")
    patient_id = clinic.get_verified_patient_id(session_token)
    if not patient_id:
        raise HTTPException(
            status_code=401,
            detail="Caller identity must be verified first using registered phone number and 4-digit PIN.",
        )
    return {
        "ok": True,
        "verified": True,
        "patient_id": patient_id,
        "appointments": clinic.list_session_appointments(session_token),
    }


@app.get("/api/overview")
def overview(
    session_token: str | None = None,
    x_operator_key: str | None = Header(default=None, alias="X-Operator-Key"),
    x_call_secret: str | None = Header(default=None, alias="X-Call-Secret"),
) -> dict[str, Any]:
    is_operator = _is_valid_operator_key(x_operator_key)
    with db_lock(conn):
        sessions = conn.execute(
            "SELECT * FROM call_sessions WHERE status != 'STANDBY' ORDER BY created_at DESC"
        ).fetchall()
        lat_rows = conn.execute(
            "SELECT payload_json FROM call_events WHERE event_type = 'latency' ORDER BY id ASC"
        ).fetchall()
        false_conf_row = conn.execute(
            "SELECT COUNT(*) FROM call_events WHERE event_type = 'verification_gate' AND json_extract(payload_json, '$.allowed') = 0"
        ).fetchone()
        spoken_false_row = conn.execute(
            "SELECT COUNT(*) FROM call_events WHERE event_type = 'false_confirmation'"
        ).fetchone()
        handoff_rows = conn.execute("SELECT * FROM handoff_tickets ORDER BY created_at DESC LIMIT 15").fetchall()
        prop_rows = conn.execute("SELECT * FROM improvement_proposals ORDER BY created_at DESC").fetchall()
        active_cfg = conn.execute("SELECT version_id FROM config_versions WHERE active = 1").fetchone()
        ticket_counts = summarize_ticket_counts(conn)
    doctors = clinic.list_public_doctors()
    appointments: list[dict[str, Any]] = []
    if session_token and _authorize_session_read(session_token, x_operator_key, x_call_secret):
        appointments = clinic.list_session_appointments(session_token)

    public_active_session_token = (
        (sessions[0]["session_token"] if sessions else None)
        if is_operator
        else next(
            (s["session_token"] for s in sessions if not clinic.is_private_session(s["session_token"])),
            None,
        )
    )

    total_calls = len(sessions)
    resolved_calls = sum(1 for s in sessions if s["resolved"] == 1)
    total_cost = round(sum(float(s["total_cost_usd"] or 0.0) for s in sessions), 6)
    cost_per_resolved = round(total_cost / resolved_calls, 6) if resolved_calls > 0 else None

    parsed_lats = [json.loads(r["payload_json"]) for r in lat_rows]
    latencies = sorted(
        float(p.get("turn_ms", 0.0))
        for p in parsed_lats
        if p.get("turn_ms") is not None
    )
    if latencies:
        p50 = round(latencies[len(latencies) // 2], 1)
        p95 = round(latencies[min(len(latencies) - 1, int(0.95 * (len(latencies) - 1)))], 1)
    else:
        sess_p50 = sorted(float(s["p50_latency_ms"]) for s in sessions if s["p50_latency_ms"] is not None)
        sess_p95 = sorted(float(s["p95_latency_ms"]) for s in sessions if s["p95_latency_ms"] is not None)
        p50 = round(sess_p50[len(sess_p50) // 2], 1) if sess_p50 else None
        p95 = round(sess_p95[len(sess_p95) - 1], 1) if sess_p95 else None
    latest_waterfall = parsed_lats[-1] if parsed_lats else None

    blocked_claims = false_conf_row[0] if false_conf_row else 0
    spoken_false = spoken_false_row[0] if spoken_false_row else 0

    handoffs = [
        {
            **{k: v for k, v in dict(r).items() if k != "summary_json"},
            "summary": _scrub_handoff_summary(json.loads(r["summary_json"]), is_operator),
        }
        for r in handoff_rows
    ]

    proposals = []
    with db_lock(conn):
        for pr in prop_rows:
            item = dict(pr)
            item["evidence_sessions"] = json.loads(item.pop("evidence_sessions_json"))
            item["proposed_diff"] = json.loads(item.pop("proposed_diff_json"))
            item["generated_test"] = json.loads(item.pop("generated_test_json"))
            item.pop("previous_snapshot_json", None)
            item["validation"] = validate_proposal(conn, str(item["id"]))
            proposals.append(item)

    completion_rate = round((resolved_calls / total_calls) * 100.0, 1) if total_calls > 0 else None

    return {
        "providers": get_provider_status(),
        "doctors": doctors,
        "ticket_counts": ticket_counts,
        "metrics": {
            "total_calls": total_calls,
            "resolved_calls": resolved_calls,
            "task_completion_rate_pct": completion_rate,
            "false_confirmations": spoken_false,
            "blocked_unverified_claims": blocked_claims,
            "p50_latency_ms": p50,
            "p95_latency_ms": p95,
            "latest_waterfall": latest_waterfall,
            "total_cost_usd": total_cost,
            "cost_per_resolved_call_usd": cost_per_resolved,
            "cost_model": "STT + LLM (cached prefix) + TTS + LiveKit WebRTC",
        },
        "chaos": chaos_state.to_dict(),
        "appointments": appointments,
        "handoff_tickets": handoffs,
        "proposals": proposals,
        "active_config_version": active_cfg["version_id"] if active_cfg else "v1",
        "active_session_token": public_active_session_token,
    }


@app.get("/api/doctors/public")
def get_public_doctors() -> dict[str, Any]:
    return {"doctors": clinic.list_public_doctors()}


@app.post("/api/admin/doctor/login")
def admin_doctor_login(request: Request, body: DoctorLoginRequest) -> dict[str, Any]:
    client_ip = request.client.host if request.client else "unknown"
    res = clinic.login_doctor(body.doctor_id, body.password, client_ip=client_ip)
    if not res.get("ok"):
        err = res.get("error", "")
        if err == "DOCTOR_LOGIN_LOCKED":
            retry = int(res.get("retry_after_seconds", 60))
            raise HTTPException(
                status_code=429,
                detail=res.get("message", "Too many failed login attempts."),
                headers={"Retry-After": str(retry)},
            )
        raise HTTPException(status_code=401, detail=res.get("message", "Invalid doctor ID or password."))
    return res


@app.post("/api/admin/doctor/logout")
def admin_doctor_logout(x_doctor_token: str | None = Header(default=None, alias="X-Doctor-Token")) -> dict[str, bool]:
    clinic.logout_doctor(x_doctor_token)
    return {"ok": True}


@app.get("/api/admin/doctor/dashboard")
def admin_doctor_dashboard(
    ticket_status: str = "ALL",
    doctor_id: str = Depends(require_doctor_token),
) -> dict[str, Any]:
    res = clinic.get_doctor_dashboard(doctor_id, ticket_status=ticket_status)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("message", "Doctor profile not found."))
    return res


@app.put("/api/admin/doctor/profile")
def admin_doctor_profile_update(
    body: DoctorProfileUpdateRequest,
    doctor_id: str = Depends(require_doctor_token),
) -> dict[str, Any]:
    res = clinic.update_doctor_profile(
        doctor_id,
        qualification=body.qualification,
        license_number=body.license_number,
        license_valid_until=body.license_valid_until,
        bio_short=body.bio_short,
        fee_inr=body.fee_inr,
        default_service=body.default_service,
        slot_updates=[{"slot_id": s.slot_id, "status": s.status} for s in body.slot_updates]
        if body.slot_updates is not None
        else None,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("message", "Could not update doctor profile."))
    return res


@app.patch("/api/admin/doctor/tickets/{ticket_id}")
def admin_doctor_ticket_update(
    ticket_id: str,
    body: TicketStatusUpdateRequest,
    doctor_id: str = Depends(require_doctor_token),
) -> dict[str, Any]:
    res = clinic.update_callback_ticket_status(doctor_id, ticket_id, body.status)
    if not res.get("ok"):
        err = res.get("error")
        code = 403 if err == "FORBIDDEN_OTHER_DOCTOR" else 404 if err == "NOT_FOUND" else 400
        raise HTTPException(status_code=code, detail=res.get("message", "Unable to update callback ticket."))
    return res


@app.post("/api/session/{session_token}/input")
def submit_session_input(
    session_token: str,
    body: SessionInputRequest,
    x_call_secret: str | None = Header(default=None, alias="X-Call-Secret"),
    x_operator_key: str | None = Header(default=None, alias="X-Operator-Key"),
) -> dict[str, Any]:
    is_op = bool(x_operator_key and secrets.compare_digest(x_operator_key, _expected_operator_key()))
    has_secret = clinic.verify_call_secret(session_token, body.call_secret or x_call_secret)
    if not is_op and not has_secret:
        raise HTTPException(status_code=401, detail="Active session capability required.")
    with db_lock(conn):
        sess = conn.execute("SELECT status FROM call_sessions WHERE session_token = ?", (session_token,)).fetchone()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found.")
    log_call_event(conn, session_token, "transcript", {"role": "user", "text": body.text.strip()})
    if body.doctor_id or body.doctor_name:
        log_call_event(
            conn,
            session_token,
            "doctor_selected",
            {
                "doctor_id": body.doctor_id,
                "doctor_name": body.doctor_name,
                "selection_id": body.selection_id,
            },
        )
    return {"ok": True}


@app.post("/api/internal/session/{session_token}/fallback-ticket", dependencies=[Depends(require_operator_key)])
def ingest_fallback_ticket(session_token: str, body: FallbackTicketIngest) -> dict[str, Any]:
    clinic.register_session(session_token=session_token, room_name="worker-room")
    return clinic.create_handoff_ticket(
        session_token=session_token,
        reason=body.reason,
        intent=body.intent,
        summary_points=body.summary_points or [body.reason],
        preferred_doctor=body.preferred_doctor,
        caller_phone=body.caller_phone,
        source=body.source,
    )


@app.post("/api/patient/reset-pin")
def reset_patient_pin(
    body: PatientPinResetRequest,
    x_call_secret: str | None = Header(default=None, alias="X-Call-Secret"),
) -> dict[str, Any]:
    res = clinic.reset_patient_pin(
        new_pin=body.new_pin,
        session_token=body.session_token,
        call_secret=body.call_secret or x_call_secret,
        patient_id=body.patient_id,
        phone=body.phone,
        current_pin=body.current_pin,
    )
    if not res.get("ok"):
        err = res.get("error", "")
        status_code = (
            429
            if err == "PIN_LOCKED"
            else 401
            if err in ("AUTH_REQUIRED", "INVALID_CREDENTIALS", "FORBIDDEN_OTHER_PATIENT")
            else 400
        )
        headers = (
            {"Retry-After": str(res["retry_after_seconds"])}
            if err == "PIN_LOCKED" and res.get("retry_after_seconds")
            else None
        )
        raise HTTPException(status_code=status_code, detail=res.get("message", "Unable to reset PIN."), headers=headers)
    return res


@app.get("/api/config/active")
def get_active_config() -> dict[str, Any]:
    with db_lock(conn):
        row = conn.execute("SELECT version_id, prompt_addendum FROM config_versions WHERE active = 1").fetchone()
    return dict(row) if row else {"version_id": "v1", "prompt_addendum": ""}


@app.post("/api/chaos", dependencies=[Depends(require_operator_key)])
def update_chaos(body: ChaosUpdate) -> dict[str, Any]:
    chaos_state.force_slot_race = body.force_slot_race
    chaos_state.force_timeout_after_commit = body.force_timeout_after_commit
    chaos_state.operator_offline = body.operator_offline
    return chaos_state.to_dict()


@app.post("/api/handoff/{ticket_id}/accept", dependencies=[Depends(require_operator_key)])
def accept_handoff(ticket_id: str) -> dict[str, Any]:
    res = clinic.accept_handoff(ticket_id=ticket_id)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail="Handoff ticket not found")

    with db_lock(conn):
        ticket = conn.execute("SELECT session_token FROM handoff_tickets WHERE id = ?", (ticket_id,)).fetchone()
        sess = (
            conn.execute("SELECT room_name FROM call_sessions WHERE session_token = ?", (ticket["session_token"],)).fetchone()
            if ticket
            else None
        )
    url, _, _ = _livekit_env()
    if sess and _livekit_ready():
        op_token = _mint_token(room_name=sess["room_name"], identity=f"operator-{ticket_id}", name="Clinic Operator")
        res["url"] = url
        res["room_name"] = sess["room_name"]
        res["operator_token"] = op_token
    return res


@app.post("/api/improvements/analyze", dependencies=[Depends(require_operator_key)])
def analyze_improvements() -> dict[str, Any]:
    with db_lock(conn):
        return {"proposals": generate_improvement_proposals(conn)}


@app.post("/api/improvements/{proposal_id}/validate", dependencies=[Depends(require_operator_key)])
def validate_improvement(proposal_id: str) -> dict[str, Any]:
    with db_lock(conn):
        res = validate_proposal(conn, proposal_id)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail="Proposal not found")
    return res


@app.post("/api/improvements/{proposal_id}/approve", dependencies=[Depends(require_operator_key)])
def approve_improvement(proposal_id: str) -> dict[str, Any]:
    with db_lock(conn):
        res = approve_proposal(conn, proposal_id)
    if not res.get("ok"):
        if res.get("error") == "VALIDATION_FAILED":
            raise HTTPException(status_code=400, detail={"error": "VALIDATION_FAILED", "details": res.get("details", [])})
        raise HTTPException(status_code=404, detail="Proposal not found")
    return res


@app.post("/api/improvements/{proposal_id}/rollback", dependencies=[Depends(require_operator_key)])
def rollback_improvement(proposal_id: str) -> dict[str, Any]:
    with db_lock(conn):
        res = rollback_proposal(conn, proposal_id)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail="Proposal not found")
    return res


@app.post("/api/internal/session/{session_token}/event", dependencies=[Depends(require_operator_key)])
def ingest_event(session_token: str, body: EventIngest) -> dict[str, bool]:
    clinic.register_session(session_token=session_token, room_name="worker-room")
    clinic.activate_session(session_token)
    log_call_event(conn, session_token, body.event_type, body.payload, turn_id=body.turn_id)
    return {"ok": True}


@app.post("/api/internal/session/{session_token}/usage", dependencies=[Depends(require_operator_key)])
def ingest_usage(session_token: str, body: UsageIngest) -> dict[str, bool]:
    clinic.register_session(session_token=session_token, room_name="worker-room")
    clinic.activate_session(session_token)
    with immediate_tx(conn):
        if body.final:
            conn.execute(
                """
                UPDATE call_sessions
                SET stt_seconds = ?, tts_chars = ?, llm_input_tokens = ?, llm_cached_tokens = ?,
                    llm_output_tokens = ?, total_cost_usd = ?, p50_latency_ms = ?, p95_latency_ms = ?,
                    resolved = ?, resolution_type = ?, status = ?, ended_at = ?
                WHERE session_token = ?
                """,
                (
                    body.stt_seconds,
                    body.tts_chars,
                    body.llm_input_tokens,
                    body.llm_cached_tokens,
                    body.llm_output_tokens,
                    body.total_cost_usd,
                    body.p50_latency_ms,
                    body.p95_latency_ms,
                    body.resolved,
                    body.resolution_type,
                    body.status,
                    now_ist_iso(),
                    session_token,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE call_sessions
                SET stt_seconds = ?, tts_chars = ?, llm_input_tokens = ?, llm_cached_tokens = ?,
                    llm_output_tokens = ?, total_cost_usd = ?, p50_latency_ms = COALESCE(?, p50_latency_ms),
                    p95_latency_ms = COALESCE(?, p95_latency_ms),
                    resolved = MAX(resolved, ?),
                    resolution_type = CASE WHEN resolved = 1 THEN resolution_type ELSE ? END,
                    status = CASE WHEN status IN ('HANDED_OFF', 'CALLBACK_PENDING') THEN status ELSE 'ACTIVE' END
                WHERE session_token = ?
                """,
                (
                    body.stt_seconds,
                    body.tts_chars,
                    body.llm_input_tokens,
                    body.llm_cached_tokens,
                    body.llm_output_tokens,
                    body.total_cost_usd,
                    body.p50_latency_ms,
                    body.p95_latency_ms,
                    body.resolved,
                    body.resolution_type,
                    session_token,
                ),
            )
    return {"ok": True}


@app.post("/api/demo/reset", dependencies=[Depends(require_operator_key)])
def reset_demo() -> dict[str, str]:
    with db_lock(conn):
        chaos_state.force_slot_race = False
        chaos_state.force_timeout_after_commit = False
        chaos_state.operator_offline = False
        reset_db_in_place(conn)
        clinic.reset_in_memory_state()
    return {"status": "reset"}


# Serve built Vite static bundle in production if present
_dist_dir = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if (_dist_dir / "assets").is_dir() and (_dist_dir / "index.html").is_file():
    app.mount("/assets", StaticFiles(directory=str(_dist_dir / "assets")), name="assets")

    @app.get("/")
    async def serve_spa(_request: Request):
        return FileResponse(str(_dist_dir / "index.html"))
