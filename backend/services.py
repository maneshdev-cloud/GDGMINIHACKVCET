"""Deterministic business services, ownership enforcement, idempotency, and fault injection."""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any

from backend.db import (
    db_lock,
    hash_pin,
    immediate_tx,
    log_call_event,
    normalize_ticket_status,
    now_ist_iso,
    seed_demo_session,
    verify_pin,
)
from backend.nlu import (
    KB_SYNONYMS,
    STOPWORDS,
    extract_oov_topics,
    is_medical_advice_query,
    normalize_multilingual_text,
    parse_caller_query,
    parse_doctor_id,
    parse_time_code,
    parse_time_period_codes,
    resolve_date_target,
)


@dataclass
class ChaosState:
    """Controllable fault-injection switches for live demo & automated failure recovery tests."""

    force_slot_race: bool = False
    force_timeout_after_commit: bool = False
    operator_offline: bool = False
    sticky_faults: bool = False

    def consume_slot_race(self) -> bool:
        if not self.force_slot_race:
            return False
        if not self.sticky_faults:
            self.force_slot_race = False
        return True

    def consume_timeout(self) -> bool:
        if not self.force_timeout_after_commit:
            return False
        if not self.sticky_faults:
            self.force_timeout_after_commit = False
        return True

    def to_dict(self) -> dict[str, bool]:
        return {
            "force_slot_race": self.force_slot_race,
            "force_timeout_after_commit": self.force_timeout_after_commit,
            "operator_offline": self.operator_offline,
            "sticky_faults": self.sticky_faults,
        }


class ClinicService:
    """Single source of truth for identity, knowledge, booking, and handoff workflows."""

    _MD_DOCTOR_IDS = ("DOC-MEHTA", "DOC-SHARMA")
    _MAX_PIN_ATTEMPTS = 5
    _PIN_LOCKOUT_SECONDS = 300.0
    _MAX_DOCTOR_LOGIN_ATTEMPTS = 5
    _DOCTOR_LOCKOUT_SECONDS = 60.0
    _DOCTOR_TOKEN_TTL_SECONDS = 14400.0

    def __init__(self, conn: sqlite3.Connection, chaos: ChaosState | None = None) -> None:
        self.conn = conn
        self.chaos = chaos or ChaosState()
        self._session_secrets: dict[str, str] = {}
        self._private_sessions: set[str] = set()
        self._pin_lock = threading.Lock()
        self._failed_pin_attempts: dict[str, list[float]] = {}
        self._doctor_lock = threading.Lock()
        self._doctor_sessions: dict[str, tuple[str, float]] = {}
        self._doctor_login_failures: dict[str, list[float]] = {}

    def reset_in_memory_state(self) -> None:
        """Clear cached call secrets, PIN failures, doctor tokens, and login lockouts on demo reset."""
        with self._pin_lock:
            self._session_secrets.clear()
            self._private_sessions.clear()
            self._failed_pin_attempts.clear()
        with self._doctor_lock:
            self._doctor_sessions.clear()
            self._doctor_login_failures.clear()

    def issue_call_secret(self, session_token: str, *, require_secret: bool = False) -> str:
        """Mint a per-session secret capability held only by the initiating caller browser."""
        secret = secrets.token_urlsafe(24)
        with self._pin_lock:
            self._session_secrets[session_token] = secret
            if require_secret:
                self._private_sessions.add(session_token)
        return secret

    def has_call_secret(self, session_token: str | None) -> bool:
        """Return True if a call capability secret was minted for session_token."""
        if not session_token:
            return False
        with self._pin_lock:
            return session_token in self._session_secrets

    def is_private_session(self, session_token: str | None) -> bool:
        """Return True if session_token belongs to a non-dry-run live call requiring capability checks."""
        if not session_token:
            return False
        with self._pin_lock:
            return session_token in self._private_sessions

    def verify_call_secret(self, session_token: str | None, candidate: str | None) -> bool:
        """Constant-time check that caller holds the secret minted for session_token."""
        if not session_token or not candidate:
            return False
        with self._pin_lock:
            expected = self._session_secrets.get(session_token)
        return bool(expected and secrets.compare_digest(expected, str(candidate).strip()))

    def _pin_attempt_keys(self, session_token: str | None, norm_phone: str | None) -> list[str]:
        keys: list[str] = []
        if norm_phone:
            keys.append(f"phone:{norm_phone}")
        if session_token:
            keys.append(f"sess:{session_token}")
        return keys

    def _is_pin_locked(self, session_token: str | None, norm_phone: str | None) -> int:
        """Return remaining lockout seconds (>0) if failed PIN attempts reached threshold."""
        now = time.monotonic()
        cutoff = now - self._PIN_LOCKOUT_SECONDS
        with self._pin_lock:
            max_retry = 0
            for key in self._pin_attempt_keys(session_token, norm_phone):
                hist = [t for t in self._failed_pin_attempts.get(key, []) if t > cutoff]
                if hist:
                    self._failed_pin_attempts[key] = hist
                else:
                    self._failed_pin_attempts.pop(key, None)
                if len(hist) >= self._MAX_PIN_ATTEMPTS:
                    retry = max(1, int(self._PIN_LOCKOUT_SECONDS - (now - hist[0]) + 1))
                    max_retry = max(max_retry, retry)
            return max_retry

    def _record_pin_failure(self, session_token: str | None, norm_phone: str | None) -> None:
        now = time.monotonic()
        cutoff = now - self._PIN_LOCKOUT_SECONDS
        with self._pin_lock:
            for key in self._pin_attempt_keys(session_token, norm_phone):
                hist = [t for t in self._failed_pin_attempts.get(key, []) if t > cutoff]
                hist.append(now)
                self._failed_pin_attempts[key] = hist

    def _clear_pin_failures(self, session_token: str | None, norm_phone: str | None) -> None:
        with self._pin_lock:
            for key in self._pin_attempt_keys(session_token, norm_phone):
                self._failed_pin_attempts.pop(key, None)

    # ------------------------------------------------------------------
    # Session & Identity Boundary
    # ------------------------------------------------------------------
    def register_session(
        self,
        session_token: str,
        room_name: str,
        speech_provider: str = "deepgram",
        llm_provider: str = "google",
        caller_label: str = "WebRTC Caller",
        status: str = "ACTIVE",
    ) -> None:
        safe_status = "STANDBY" if str(status or "").upper() == "STANDBY" else "ACTIVE"
        with immediate_tx(self.conn):
            self.conn.execute(
                """
                INSERT OR IGNORE INTO call_sessions
                (session_token, room_name, caller_label, speech_provider, llm_provider, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (session_token, room_name, caller_label, speech_provider, llm_provider, safe_status, now_ist_iso()),
            )

    def activate_session(self, session_token: str) -> dict[str, Any]:
        """Promote a pre-warmed STANDBY session to ACTIVE idempotently when the caller starts the call."""
        with immediate_tx(self.conn):
            row = self.conn.execute(
                "SELECT session_token, status, verified_patient_id FROM call_sessions WHERE session_token = ?",
                (session_token,),
            ).fetchone()
            if not row:
                return {"ok": False, "error": "NOT_FOUND"}
            cur_status = str(row["status"] or "ACTIVE")
            if cur_status == "STANDBY":
                self.conn.execute(
                    "UPDATE call_sessions SET status = 'ACTIVE' WHERE session_token = ?",
                    (session_token,),
                )
                cur_status = "ACTIVE"
        return {
            "ok": True,
            "session_token": session_token,
            "status": cur_status,
        }

    def prune_stale_standby_sessions(self, *, keep_latest: int = 8) -> None:
        """Remove abandoned unactivated STANDBY sessions with no events so pre-warming never bloats SQLite."""
        with immediate_tx(self.conn):
            rows = self.conn.execute(
                """
                SELECT cs.session_token
                FROM call_sessions cs
                WHERE cs.status = 'STANDBY'
                  AND NOT EXISTS (SELECT 1 FROM call_events ce WHERE ce.session_token = cs.session_token)
                ORDER BY cs.created_at DESC
                """
            ).fetchall()
            stale = [r["session_token"] for r in rows[keep_latest:]]
            if stale:
                placeholders = ",".join("?" for _ in stale)
                self.conn.execute(
                    f"DELETE FROM call_sessions WHERE session_token IN ({placeholders}) AND status = 'STANDBY'",
                    tuple(stale),
                )

    def _get_session(self, session_token: str) -> sqlite3.Row:
        with db_lock(self.conn):
            row = self.conn.execute(
                "SELECT * FROM call_sessions WHERE session_token = ?",
                (session_token,),
            ).fetchone()
            if not row:
                seed_demo_session(self.conn, session_token, "unknown-room")
                row = self.conn.execute(
                    "SELECT * FROM call_sessions WHERE session_token = ?",
                    (session_token,),
                ).fetchone()
            return row

    @staticmethod
    def _normalize_phone(phone: str) -> str:
        digits = re.sub(r"\D", "", phone or "")
        return digits[-10:] if len(digits) >= 10 else digits

    def check_patient_by_phone(self, phone: str, session_token: str | None = None) -> dict[str, Any]:
        """Lookup whether a phone number is registered without leaking private patient fields."""
        norm_phone = self._normalize_phone(str(phone or ""))
        if len(norm_phone) < 10:
            return {
                "exists": False,
                "valid_phone": False,
                "message": "Please ask for a valid 10-digit phone number first.",
            }
        with db_lock(self.conn):
            row = self.conn.execute("SELECT 1 FROM patients WHERE phone = ?", (norm_phone,)).fetchone()
        exists = row is not None
        if session_token:
            log_call_event(
                self.conn,
                session_token,
                "phone_lookup",
                {"exists": exists, "phone_tail": norm_phone[-4:]},
            )
        return {
            "exists": exists,
            "valid_phone": True,
            "phone_last4": norm_phone[-4:],
            "message": (
                "Existing caller found. Ask for their 4-digit PIN and call verify_caller."
                if exists
                else "New patient number. Ask for their full name and a 4-digit PIN, then call register_patient."
            ),
        }

    def register_patient(
        self,
        session_token: str,
        name: str,
        phone: str,
        pin: str,
        dob: str = "1990-01-01",
    ) -> dict[str, Any]:
        """Register a new patient with a PBKDF2-SHA256 hashed 4-digit PIN and verify this session."""
        self._get_session(session_token)
        clean_name = re.sub(r"\s+", " ", str(name or "").strip())
        norm_phone = self._normalize_phone(str(phone or ""))
        clean_pin = re.sub(r"\D", "", str(pin or ""))
        clean_dob = str(dob or "1990-01-01").strip()[:16] or "1990-01-01"

        if len(clean_name) < 2 or len(clean_name) > 80:
            return {
                "ok": False,
                "registered": False,
                "verified": False,
                "error": "INVALID_NAME",
                "message": "Please provide the patient's full name.",
            }
        if len(norm_phone) < 10:
            return {
                "ok": False,
                "registered": False,
                "verified": False,
                "error": "INVALID_PHONE",
                "message": "Please provide a valid 10-digit phone number.",
            }
        if len(clean_pin) != 4:
            return {
                "ok": False,
                "registered": False,
                "verified": False,
                "error": "INVALID_PIN",
                "message": "Please choose a 4-digit numeric PIN.",
            }

        hashed = hash_pin(clean_pin)
        patient_id = f"PAT-{uuid.uuid4().hex[:6].upper()}"
        try:
            with immediate_tx(self.conn):
                existing = self.conn.execute(
                    "SELECT id FROM patients WHERE phone = ?",
                    (norm_phone,),
                ).fetchone()
                if existing:
                    return {
                        "ok": False,
                        "registered": False,
                        "verified": False,
                        "error": "PHONE_ALREADY_REGISTERED",
                        "message": "This phone number is already registered. Ask for their 4-digit PIN and verify with verify_caller.",
                    }
                self.conn.execute(
                    "INSERT INTO patients (id, name, phone, pin, dob) VALUES (?, ?, ?, ?, ?)",
                    (patient_id, clean_name, norm_phone, hashed, clean_dob),
                )
                self.conn.execute(
                    """
                    UPDATE call_sessions
                    SET verified_patient_id = ?, verified_at = ?
                    WHERE session_token = ?
                    """,
                    (patient_id, now_ist_iso(), session_token),
                )
        except sqlite3.IntegrityError:
            return {
                "ok": False,
                "registered": False,
                "verified": False,
                "error": "PHONE_ALREADY_REGISTERED",
                "message": "This phone number is already registered. Ask for their 4-digit PIN and verify with verify_caller.",
            }

        log_call_event(
            self.conn,
            session_token,
            "auth_verified",
            {"patient_id": patient_id, "patient_name": clean_name, "new_patient": True},
        )
        return {
            "ok": True,
            "registered": True,
            "verified": True,
            "patient_id": patient_id,
            "patient_name": clean_name,
            "phone_last4": norm_phone[-4:],
            "message": f"New patient profile registered and verified for {clean_name}.",
        }

    def reset_patient_pin(
        self,
        *,
        new_pin: str,
        session_token: str | None = None,
        call_secret: str | None = None,
        phone: str | None = None,
        patient_id: str | None = None,
        current_pin: str | None = None,
    ) -> dict[str, Any]:
        """Securely update and PBKDF2-SHA256 re-hash a patient's 4-digit PIN with anti-bruteforce & session-capability checks."""
        clean_new = re.sub(r"\D", "", str(new_pin or ""))
        if len(clean_new) != 4:
            return {
                "ok": False,
                "error": "INVALID_NEW_PIN",
                "message": "New PIN must be exactly 4 digits.",
            }

        target_row: sqlite3.Row | None = None
        verified_by_session = False

        # In-call PIN reset without current_pin requires BOTH an active verified session AND its caller-held secret.
        if session_token and self.verify_call_secret(session_token, call_secret):
            with db_lock(self.conn):
                sess = self.conn.execute(
                    "SELECT verified_patient_id, status FROM call_sessions WHERE session_token = ?",
                    (session_token,),
                ).fetchone()
            sess_pid = sess["verified_patient_id"] if (sess and sess["status"] == "ACTIVE") else None
            if sess_pid:
                if patient_id and patient_id != sess_pid:
                    return {
                        "ok": False,
                        "error": "FORBIDDEN_OTHER_PATIENT",
                        "message": "Session is verified for a different patient.",
                    }
                with db_lock(self.conn):
                    target_row = self.conn.execute(
                        "SELECT id, name, phone, pin FROM patients WHERE id = ?",
                        (sess_pid,),
                    ).fetchone()
                verified_by_session = target_row is not None

        if target_row is None:
            norm_phone = self._normalize_phone(str(phone or ""))
            clean_curr = re.sub(r"\D", "", str(current_pin or ""))
            if not norm_phone or len(norm_phone) < 10 or len(clean_curr) != 4:
                return {
                    "ok": False,
                    "error": "AUTH_REQUIRED",
                    "message": "Provide your registered 10-digit phone number and current 4-digit PIN (or reset during your verified active call).",
                }

            retry_wait = self._is_pin_locked(session_token, norm_phone)
            if retry_wait > 0:
                return {
                    "ok": False,
                    "error": "PIN_LOCKED",
                    "retry_after_seconds": retry_wait,
                    "message": f"Too many failed PIN attempts. Please wait {retry_wait}s or contact the clinic desk.",
                }

            with db_lock(self.conn):
                target_row = self.conn.execute(
                    "SELECT id, name, phone, pin FROM patients WHERE phone = ?",
                    (norm_phone,),
                ).fetchone()

            if not target_row or not verify_pin(target_row["pin"], clean_curr):
                self._record_pin_failure(session_token, norm_phone)
                if session_token:
                    log_call_event(
                        self.conn,
                        session_token,
                        "pin_reset_denied",
                        {"phone_tail": norm_phone[-4:] if norm_phone else ""},
                    )
                return {
                    "ok": False,
                    "error": "INVALID_CREDENTIALS",
                    "message": "Phone number or current 4-digit PIN did not match our records.",
                }
            self._clear_pin_failures(session_token, norm_phone)

        new_hash = hash_pin(clean_new)
        with immediate_tx(self.conn):
            self.conn.execute(
                "UPDATE patients SET pin = ? WHERE id = ?",
                (new_hash, target_row["id"]),
            )
        if session_token:
            log_call_event(
                self.conn,
                session_token,
                "pin_reset",
                {"patient_id": target_row["id"], "method": "settings_ui"},
            )
        return {
            "ok": True,
            "patient_id": target_row["id"],
            "patient_name": target_row["name"],
            "message": f"4-digit PIN updated securely for {target_row['name']}.",
        }

    def verify_caller(self, session_token: str, phone: str, pin: str) -> dict[str, Any]:
        """Authenticate caller by phone + 4-digit PIN and bind identity server-side."""
        self._get_session(session_token)
        raw_phone = str(phone or "")
        raw_pin = str(pin or "")
        if len(raw_phone) > 32 or len(raw_pin) > 16:
            return {
                "verified": False,
                "error": "INVALID_INPUT",
                "message": "Invalid phone or PIN length.",
            }
        norm_phone = self._normalize_phone(raw_phone)
        clean_pin = re.sub(r"\D", "", raw_pin)
        if len(norm_phone) < 10 or len(clean_pin) != 4:
            return {
                "verified": False,
                "error": "INVALID_CREDENTIALS",
                "message": "Please provide a valid 10-digit phone number and 4-digit PIN.",
            }

        retry_wait = self._is_pin_locked(session_token, norm_phone)
        if retry_wait > 0:
            log_call_event(
                self.conn,
                session_token,
                "pin_lockout",
                {"phone_tail": norm_phone[-4:], "retry_after_seconds": retry_wait},
            )
            return {
                "verified": False,
                "error": "PIN_LOCKED",
                "retry_after_seconds": retry_wait,
                "message": (
                    "Too many incorrect PIN attempts. For security, verification is locked for 5 minutes—"
                    "please offer a human desk callback ticket."
                ),
            }

        with db_lock(self.conn):
            patient = self.conn.execute(
                "SELECT id, name, phone, pin FROM patients WHERE phone = ?",
                (norm_phone,),
            ).fetchone()

        if not patient or not verify_pin(patient["pin"], clean_pin):
            self._record_pin_failure(session_token, norm_phone)
            log_call_event(
                self.conn,
                session_token,
                "auth_failed",
                {"phone_tail": norm_phone[-4:] if norm_phone else ""},
            )
            return {
                "verified": False,
                "error": "INVALID_CREDENTIALS",
                "message": "Phone number or 4-digit PIN did not match our records.",
            }
        self._clear_pin_failures(session_token, norm_phone)

        with immediate_tx(self.conn):
            self.conn.execute(
                """
                UPDATE call_sessions
                SET verified_patient_id = ?, verified_at = ?
                WHERE session_token = ?
                """,
                (patient["id"], now_ist_iso(), session_token),
            )
        log_call_event(
            self.conn,
            session_token,
            "auth_verified",
            {"patient_id": patient["id"], "patient_name": patient["name"]},
        )
        return {
            "verified": True,
            "patient_id": patient["id"],
            "patient_name": patient["name"],
            "message": f"Identity verified for {patient['name']}.",
        }

    def _require_verified_patient(self, session_token: str) -> tuple[str | None, dict[str, Any] | None]:
        sess = self._get_session(session_token)
        pid = sess["verified_patient_id"]
        if not pid:
            return None, {
                "ok": False,
                "db_verified": False,
                "error": "AUTH_REQUIRED",
                "message": "Caller identity must be verified first using registered phone number and 4-digit PIN.",
            }
        return pid, None

    # ------------------------------------------------------------------
    # Public Doctors Roster & Protected Doctor Admin Workspace
    # ------------------------------------------------------------------
    @staticmethod
    def _safe_doctor_row(row: sqlite3.Row, available_slot_count: int | None = None) -> dict[str, Any]:
        item = {
            "id": row["id"],
            "name": row["name"],
            "specialty": row["specialty"],
            "default_service": row["default_service"],
            "fee_inr": row["fee_inr"],
            "qualification": row["qualification"],
            "license_number": row["license_number"],
            "license_valid_until": row["license_valid_until"],
            "role_type": row["role_type"],
            "bio_short": row["bio_short"],
        }
        if available_slot_count is not None:
            item["available_slot_count"] = available_slot_count
        return item

    def list_public_doctors(self) -> list[dict[str, Any]]:
        """Return non-sensitive clinic doctor roster and open slot counts (never includes password hashes)."""
        with db_lock(self.conn):
            rows = self.conn.execute(
                """
                SELECT d.id, d.name, d.specialty, d.default_service, d.fee_inr,
                       d.qualification, d.license_number, d.license_valid_until, d.role_type, d.bio_short,
                       SUM(CASE WHEN s.status = 'OPEN' THEN 1 ELSE 0 END) AS open_slots
                FROM doctors d
                LEFT JOIN slots s ON s.doctor_id = d.id
                GROUP BY d.id
                ORDER BY d.id ASC
                """
            ).fetchall()
        return [self._safe_doctor_row(r, int(r["open_slots"] or 0)) for r in rows]

    def _is_doctor_locked(self, doctor_id: str, client_ip: str = "") -> int:
        now = time.monotonic()
        cutoff = now - self._DOCTOR_LOCKOUT_SECONDS
        keys = [f"doc:{doctor_id}"]
        if client_ip:
            keys.append(f"ip:{client_ip}")
        with self._doctor_lock:
            max_retry = 0
            for k in keys:
                hist = [t for t in self._doctor_login_failures.get(k, []) if t > cutoff]
                if hist:
                    self._doctor_login_failures[k] = hist
                else:
                    self._doctor_login_failures.pop(k, None)
                if len(hist) >= self._MAX_DOCTOR_LOGIN_ATTEMPTS:
                    retry = max(1, int(self._DOCTOR_LOCKOUT_SECONDS - (now - hist[0]) + 1))
                    max_retry = max(max_retry, retry)
            return max_retry

    def _record_doctor_failure(self, doctor_id: str, client_ip: str = "") -> None:
        now = time.monotonic()
        cutoff = now - self._DOCTOR_LOCKOUT_SECONDS
        keys = [f"doc:{doctor_id}"]
        if client_ip:
            keys.append(f"ip:{client_ip}")
        with self._doctor_lock:
            for k in keys:
                hist = [t for t in self._doctor_login_failures.get(k, []) if t > cutoff]
                hist.append(now)
                self._doctor_login_failures[k] = hist

    def _clear_doctor_failures(self, doctor_id: str, client_ip: str = "") -> None:
        keys = [f"doc:{doctor_id}"]
        if client_ip:
            keys.append(f"ip:{client_ip}")
        with self._doctor_lock:
            for k in keys:
                self._doctor_login_failures.pop(k, None)

    def login_doctor(self, doctor_id: str, password: str, client_ip: str = "") -> dict[str, Any]:
        """Authenticate doctor credentials via PBKDF2-SHA256 with brute-force lockout protection."""
        clean_id = str(doctor_id or "").strip().upper()
        clean_pw = str(password or "")
        retry_wait = self._is_doctor_locked(clean_id, client_ip)
        if retry_wait > 0:
            return {
                "ok": False,
                "error": "DOCTOR_LOGIN_LOCKED",
                "retry_after_seconds": retry_wait,
                "message": f"Too many invalid login attempts. Please wait {retry_wait}s and try again.",
            }

        if not clean_id or not clean_pw:
            return {
                "ok": False,
                "error": "INVALID_DOCTOR_CREDENTIALS",
                "message": "Invalid doctor ID or password.",
            }

        with db_lock(self.conn):
            row = self.conn.execute("SELECT * FROM doctors WHERE id = ?", (clean_id,)).fetchone()
        stored_hash = row["admin_password_hash"] if row else ""
        if not row or not stored_hash or not verify_pin(stored_hash, clean_pw):
            self._record_doctor_failure(clean_id, client_ip)
            post_wait = self._is_doctor_locked(clean_id, client_ip)
            if post_wait > 0:
                return {
                    "ok": False,
                    "error": "DOCTOR_LOGIN_LOCKED",
                    "retry_after_seconds": post_wait,
                    "message": f"Too many invalid login attempts. Locked for {post_wait}s.",
                }
            return {
                "ok": False,
                "error": "INVALID_DOCTOR_CREDENTIALS",
                "message": "Invalid doctor ID or password.",
            }

        self._clear_doctor_failures(clean_id, client_ip)
        token = f"doc_{secrets.token_urlsafe(32)}"
        now_mono = time.monotonic()
        expires_at = now_mono + self._DOCTOR_TOKEN_TTL_SECONDS
        with self._doctor_lock:
            if len(self._doctor_sessions) >= 64:
                expired_keys = [tok for tok, (_did, exp_ts) in self._doctor_sessions.items() if now_mono >= exp_ts]
                for tok in expired_keys:
                    self._doctor_sessions.pop(tok, None)
            self._doctor_sessions[token] = (clean_id, expires_at)
        return {
            "ok": True,
            "token": token,
            "expires_in_seconds": int(self._DOCTOR_TOKEN_TTL_SECONDS),
            "doctor": self._safe_doctor_row(row),
        }

    def logout_doctor(self, token: str | None) -> None:
        if token:
            with self._doctor_lock:
                self._doctor_sessions.pop(str(token).strip(), None)

    def authenticate_doctor_token(self, token: str | None) -> str | None:
        """Return doctor_id if X-Doctor-Token is valid and unexpired, else None."""
        if not token:
            return None
        clean = str(token).strip()
        now = time.monotonic()
        with self._doctor_lock:
            rec = self._doctor_sessions.get(clean)
            if rec is None:
                return None
            doc_id, exp = rec
            if now >= exp:
                self._doctor_sessions.pop(clean, None)
                return None
            return doc_id

    def get_doctor_dashboard(self, doctor_id: str, ticket_status: str = "ALL") -> dict[str, Any]:
        """Return authenticated doctor's own profile, bookings, callback tickets, and schedule slots."""
        status_filter = str(ticket_status or "ALL").strip().upper()
        with db_lock(self.conn):
            doc_row = self.conn.execute("SELECT * FROM doctors WHERE id = ?", (doctor_id,)).fetchone()
            if not doc_row:
                return {"ok": False, "error": "NOT_FOUND", "message": "Doctor profile not found."}
            bookings = [
                dict(r)
                for r in self.conn.execute(
                    """
                    SELECT a.id, a.patient_id, p.name AS patient_name, p.phone AS patient_phone,
                           a.service_type, a.slot_id, s.date_label, s.time_label, s.start_iso,
                           a.status, a.notes, a.created_at, a.updated_at
                    FROM appointments a
                    JOIN patients p ON p.id = a.patient_id
                    JOIN slots s ON s.id = a.slot_id
                    WHERE a.doctor_id = ?
                    ORDER BY s.start_iso DESC, a.updated_at DESC
                    """,
                    (doctor_id,),
                ).fetchall()
            ]
            if status_filter in ("PENDING", "RESOLVED"):
                all_doc_tickets = [
                    {**dict(r), "status": normalize_ticket_status(r["status"])}
                    for r in self.conn.execute(
                        """
                        SELECT ticket_id, session_token, patient_id, patient_phone, patient_name,
                               doctor_id, reason, status, source, resolved_by, resolved_at, created_at
                        FROM callback_tickets
                        WHERE doctor_id = ?
                        ORDER BY created_at DESC
                        """,
                        (doctor_id,),
                    ).fetchall()
                ]
                tickets = [t for t in all_doc_tickets if t["status"] == status_filter]
            else:
                tickets = [
                    {**dict(r), "status": normalize_ticket_status(r["status"])}
                    for r in self.conn.execute(
                        """
                        SELECT ticket_id, session_token, patient_id, patient_phone, patient_name,
                               doctor_id, reason, status, source, resolved_by, resolved_at, created_at
                        FROM callback_tickets
                        WHERE doctor_id = ?
                        ORDER BY CASE WHEN status = 'PENDING' THEN 0 ELSE 1 END, created_at DESC
                        """,
                        (doctor_id,),
                    ).fetchall()
                ]
            slots = [
                dict(r)
                for r in self.conn.execute(
                    """
                    SELECT id AS slot_id, service_type, start_iso, date_label, time_label, status
                    FROM slots
                    WHERE doctor_id = ?
                    ORDER BY start_iso ASC
                    """,
                    (doctor_id,),
                ).fetchall()
            ]
        open_count = sum(1 for s in slots if s["status"] == "OPEN")
        return {
            "ok": True,
            "doctor": self._safe_doctor_row(doc_row, open_count),
            "bookings": bookings,
            "callback_tickets": tickets,
            "slots": slots,
        }

    def update_doctor_profile(
        self,
        doctor_id: str,
        *,
        qualification: str | None = None,
        license_number: str | None = None,
        license_valid_until: str | None = None,
        bio_short: str | None = None,
        fee_inr: int | None = None,
        default_service: str | None = None,
        slot_updates: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Update authenticated doctor's credentials and non-booked schedule availability in SQLite."""
        with immediate_tx(self.conn):
            doc_row = self.conn.execute("SELECT * FROM doctors WHERE id = ?", (doctor_id,)).fetchone()
            if not doc_row:
                return {"ok": False, "error": "NOT_FOUND", "message": "Doctor profile not found."}

            new_qual = (qualification.strip()[:120] if qualification is not None else doc_row["qualification"])
            new_lic = (license_number.strip()[:64] if license_number is not None else doc_row["license_number"])
            new_exp = (license_valid_until.strip()[:16] if license_valid_until is not None else doc_row["license_valid_until"])
            new_bio = (bio_short.strip()[:240] if bio_short is not None else doc_row["bio_short"])
            new_fee = int(fee_inr) if fee_inr is not None else int(doc_row["fee_inr"])
            new_svc = (default_service.strip()[:80] if default_service is not None else doc_row["default_service"])

            if not new_qual or not new_lic or not re.match(r"^\d{4}-\d{2}-\d{2}$", new_exp):
                return {
                    "ok": False,
                    "error": "INVALID_PROFILE_INPUT",
                    "message": "Provide qualification, license number, and license expiry date (YYYY-MM-DD).",
                }

            self.conn.execute(
                """
                UPDATE doctors
                SET qualification = ?, license_number = ?, license_valid_until = ?,
                    bio_short = ?, fee_inr = ?, default_service = ?
                WHERE id = ?
                """,
                (new_qual, new_lic, new_exp, new_bio, new_fee, new_svc, doctor_id),
            )

            for item in slot_updates or []:
                sid = str(item.get("slot_id") or "").strip()
                target_st = str(item.get("status") or "").strip().upper()
                if not sid or target_st not in ("OPEN", "BLOCKED"):
                    continue
                self.conn.execute(
                    "UPDATE slots SET status = ? WHERE id = ? AND doctor_id = ? AND status IN ('OPEN', 'BLOCKED')",
                    (target_st, sid, doctor_id),
                )

            updated = self.conn.execute("SELECT * FROM doctors WHERE id = ?", (doctor_id,)).fetchone()
            open_cnt = self.conn.execute(
                "SELECT COUNT(*) FROM slots WHERE doctor_id = ? AND status = 'OPEN'", (doctor_id,)
            ).fetchone()[0]
        return {"ok": True, "doctor": self._safe_doctor_row(updated, int(open_cnt))}

    def update_callback_ticket_status(self, doctor_id: str, ticket_id: str, status: str) -> dict[str, Any]:
        """Mark a doctor-owned callback ticket PENDING or RESOLVED atomically."""
        clean_tid = str(ticket_id or "").strip().upper()
        clean_st = str(status or "").strip().upper()
        if clean_st not in ("PENDING", "RESOLVED"):
            return {"ok": False, "error": "INVALID_STATUS", "message": "Status must be PENDING or RESOLVED."}
        with immediate_tx(self.conn):
            row = self.conn.execute("SELECT * FROM callback_tickets WHERE ticket_id = ?", (clean_tid,)).fetchone()
            if not row:
                return {"ok": False, "error": "NOT_FOUND", "message": "Callback ticket not found."}
            if row["doctor_id"] != doctor_id:
                return {
                    "ok": False,
                    "error": "FORBIDDEN_OTHER_DOCTOR",
                    "message": "Access denied: ticket is assigned to a different doctor.",
                }
            resolved_at = now_ist_iso() if clean_st == "RESOLVED" else None
            resolved_by = doctor_id if clean_st == "RESOLVED" else None
            self.conn.execute(
                """
                UPDATE callback_tickets
                SET status = ?, resolved_by = ?, resolved_at = ?
                WHERE ticket_id = ?
                """,
                (clean_st, resolved_by, resolved_at, clean_tid),
            )
            self.conn.execute(
                "UPDATE handoff_tickets SET status = ? WHERE id = ?",
                (clean_st, clean_tid),
            )
            updated = self.conn.execute("SELECT * FROM callback_tickets WHERE ticket_id = ?", (clean_tid,)).fetchone()
        return {"ok": True, "ticket": dict(updated)}

    # ------------------------------------------------------------------
    # Grounded Knowledge Base (SQLite FTS5 + Multilingual + Abstention)
    # ------------------------------------------------------------------
    def search_business_facts(self, query: str, session_token: str | None = None) -> dict[str, Any]:
        """Search approved clinic KB facts (EN/HI/Hinglish). Returns matched=False when unsupported."""
        bounded_query = (query or "")[:300]
        norm_query = normalize_multilingual_text(bounded_query)

        # Reject medical advice / diagnosis / drug prescription questions cleanly
        if is_medical_advice_query(bounded_query):
            result = {
                "matched": False,
                "facts": [],
                "abstain_reason": "MEDICAL_ADVICE_BOUNDARY",
                "message": (
                    "This clinic voice desk cannot provide medical diagnosis or prescriptions. "
                    "For chest pain or emergencies, call 108 or visit the nearest hospital."
                ),
            }
            if session_token:
                log_call_event(self.conn, session_token, "kb_lookup", {"query": bounded_query, "matched": False})
            return result

        # Reject out-of-KB procedures/topics unless an active approved KB entry covers that token cleanly
        def _token_matches_bag(tok: str, bag: set[str]) -> bool:
            if tok in bag:
                return True
            if len(tok) >= 4:
                tok_stem = tok[: max(4, len(tok) - 4)]
                return any(
                    (ht.startswith(tok) and len(ht) - len(tok) <= 4)
                    or (len(ht) >= 4 and tok.startswith(ht) and len(tok) - len(ht) <= 4)
                    or (len(tok) >= 7 and len(ht) >= 7 and ht.startswith(tok_stem))
                    for ht in bag
                )
            return False

        oov_candidates = extract_oov_topics(bounded_query)
        if oov_candidates:
            active_rows = self.conn.execute(
                "SELECT title, content FROM kb_facts WHERE active = 1 AND source_id != 'KB-SAFETY'"
            ).fetchall()
            kb_word_bag = set(
                re.findall(r"[a-z0-9]+", " ".join(f"{r['title']} {r['content']}" for r in active_rows).lower())
            )
            for oov_tok in oov_candidates:
                if not _token_matches_bag(oov_tok, kb_word_bag):
                    result = {
                        "matched": False,
                        "facts": [],
                        "abstain_reason": "OUT_OF_KB",
                        "message": "No verified clinic information found for this query. Abstain and offer desk escalation.",
                    }
                    if session_token:
                        log_call_event(self.conn, session_token, "kb_lookup", {"query": bounded_query, "matched": False})
                    return result

        raw_tokens = re.findall(r"[a-zA-Z0-9]+", norm_query.lower())
        direct_terms: list[str] = []
        synonym_terms: list[str] = []
        for tok in raw_tokens:
            if tok in STOPWORDS or len(tok) < 2:
                continue
            direct_terms.append(tok)
            if tok in KB_SYNONYMS:
                synonym_terms.extend(KB_SYNONYMS[tok])

        direct_terms = list(dict.fromkeys(direct_terms))
        terms = list(dict.fromkeys([*direct_terms, *synonym_terms]))
        if not terms:
            result = {
                "matched": False,
                "facts": [],
                "message": "No verified clinic information found for this query. Abstain and offer desk escalation.",
            }
            if session_token:
                log_call_event(self.conn, session_token, "kb_lookup", {"query": bounded_query, "matched": False})
            return result

        # Quote every token so FTS5 operators (OR/AND/NOT/NEAR) can never cause syntax injection.
        fts_expr = " OR ".join(f'"{t}"*' for t in terms[:12])
        rows = self.conn.execute(
            """
            SELECT f.source_id, f.category, f.title, f.content, bm25(kb_fts) AS rank
            FROM kb_fts
            JOIN kb_facts f ON f.source_id = kb_fts.source_id
            WHERE f.active = 1 AND kb_fts MATCH ?
            ORDER BY rank
            LIMIT 5
            """,
            (fts_expr,),
        ).fetchall()

        min_required = 1 if len(direct_terms) <= 2 else max(2, int(0.35 * len(direct_terms) + 0.5))
        scored_facts: list[dict[str, Any]] = []

        for row in rows:
            haystack_bag = set(re.findall(r"[a-z0-9]+", f"{row['title']} {row['content']}".lower()))
            direct_hits = sum(1 for t in direct_terms if _token_matches_bag(t, haystack_bag))
            total_hits = sum(1 for t in terms if _token_matches_bag(t, haystack_bag))
            if total_hits >= min_required:
                score = direct_hits * 2 + (total_hits - direct_hits)
                scored_facts.append(
                    {
                        "source_id": row["source_id"],
                        "category": row["category"],
                        "title": row["title"],
                        "snippet": row["content"],
                        "overlap": total_hits,
                        "score": score,
                    }
                )

        if not scored_facts:
            result = {
                "matched": False,
                "facts": [],
                "message": "No verified clinic information found for this query. Abstain and offer desk escalation.",
            }
            if session_token:
                log_call_event(self.conn, session_token, "kb_lookup", {"query": bounded_query, "matched": False})
            return result

        scored_facts.sort(key=lambda item: (item["score"], item["overlap"]), reverse=True)
        top = scored_facts[:2]
        if session_token:
            log_call_event(
                self.conn,
                session_token,
                "kb_lookup",
                {"query": bounded_query, "matched": True, "source_ids": [f["source_id"] for f in top]},
            )
        return {"matched": True, "facts": top}

    # ------------------------------------------------------------------
    # Slots & Read Operations
    # ------------------------------------------------------------------
    def _nearest_open_slots(
        self,
        doctor_id: str | None = None,
        service_type: str | None = None,
        exclude_slot_id: str | None = None,
        target_date: str | None = None,
        target_time: str | None = None,
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        if exclude_slot_id:
            seen_ids.add(exclude_slot_id)

        def _fetch(
            doc_filter: str | None,
            svc_filter: str | None,
            take: int,
            date_eq: str | None = None,
            time_suffix: str | None = None,
        ) -> list[dict[str, Any]]:
            clauses = ["s.status = 'OPEN'"]
            params: list[Any] = []
            if doc_filter:
                clauses.append("s.doctor_id = ?")
                params.append(doc_filter)
            if svc_filter:
                clauses.append("LOWER(s.service_type) LIKE ?")
                params.append(f"%{svc_filter.lower()}%")
            if date_eq:
                clauses.append("SUBSTR(s.start_iso, 1, 10) = ?")
                params.append(date_eq)
            if time_suffix:
                clauses.append("s.id LIKE ?")
                params.append(f"%-{time_suffix}")
            if seen_ids:
                placeholders = ",".join("?" for _ in seen_ids)
                clauses.append(f"s.id NOT IN ({placeholders})")
                params.extend(sorted(seen_ids))

            sql = f"""
                SELECT s.id AS slot_id, s.doctor_id, d.name AS doctor_name, d.specialty, d.fee_inr,
                       s.service_type, s.start_iso, s.date_label, s.time_label, s.display_label
                FROM slots s
                JOIN doctors d ON d.id = s.doctor_id
                WHERE {' AND '.join(clauses)}
                ORDER BY s.start_iso ASC
                LIMIT ?
            """
            params.append(take)
            rows = [dict(r) for r in self.conn.execute(sql, params).fetchall()]
            for item in rows:
                seen_ids.add(item["slot_id"])
            results.extend(rows)
            return rows

        if doctor_id in self._MD_DOCTOR_IDS:
            other_md = "DOC-SHARMA" if doctor_id == "DOC-MEHTA" else "DOC-MEHTA"
            # 1) Next open slot with the requested MD doctor
            _fetch(doctor_id, service_type, 1)
            # 2) Matching date/time (or next open) slot with the peer MD doctor
            if len(results) < limit and (target_date or target_time):
                _fetch(other_md, None, 1, date_eq=target_date, time_suffix=target_time)
            if len(results) < limit and not any(r["doctor_id"] == other_md for r in results):
                _fetch(other_md, None, 1)
            # 3) Fill remaining slots from requested MD doctor first, then peer MD
            if len(results) < limit:
                _fetch(doctor_id, service_type, limit - len(results))
            if len(results) < limit:
                _fetch(other_md, None, limit - len(results))
        elif doctor_id or service_type:
            _fetch(doctor_id, service_type, limit)

        if len(results) < limit:
            _fetch(None, None, limit - len(results))

        return results[:limit]

    def list_available_slots(
        self,
        service_or_doctor: str = "",
        date_hint: str = "",
        limit: int = 6,
    ) -> dict[str, Any]:
        """Return opaque slot references and local IST labels for available slots (EN/HI/Hinglish aware)."""
        query = normalize_multilingual_text((service_or_doctor or "")[:120]).strip().lower()
        date_q = normalize_multilingual_text((date_hint or "")[:120]).strip().lower()

        with db_lock(self.conn):
            rows = self.conn.execute(
                """
                SELECT s.id AS slot_id, s.doctor_id, d.name AS doctor_name, d.specialty, d.fee_inr,
                       s.service_type, s.start_iso, s.date_label, s.time_label, s.display_label
                FROM slots s
                JOIN doctors d ON d.id = s.doctor_id
                WHERE s.status = 'OPEN'
                ORDER BY s.start_iso ASC
                """
            ).fetchall()
            all_dates = [
                r["start_iso"]
                for r in self.conn.execute("SELECT DISTINCT start_iso FROM slots ORDER BY start_iso ASC").fetchall()
            ]
        resolved_doc_id = parse_doctor_id(query) if query else None
        target_date = resolve_date_target(date_q, all_dates) if date_q else None
        target_time = parse_time_code(date_q) if date_q else None
        period_codes = parse_time_period_codes(date_q) if (date_q and not target_time) else []

        filtered: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            doc_blob = f"{r['doctor_name']} {r['specialty']} {r['service_type']} {r['doctor_id']}".lower()
            date_blob = f"{r['date_label']} {r['time_label']} {r['start_iso']}".lower()

            if query:
                if resolved_doc_id:
                    if r["doctor_id"] != resolved_doc_id:
                        continue
                elif not any(tok in doc_blob for tok in query.split() if len(tok) > 2):
                    continue

            if date_q:
                if target_date and r["start_iso"][:10] != target_date:
                    continue
                if target_time and not r["slot_id"].endswith(f"-{target_time}"):
                    continue
                if period_codes and not any(r["slot_id"].endswith(f"-{pc}") for pc in period_codes):
                    continue
                if not target_date and not target_time and not period_codes:
                    if not any(tok in date_blob for tok in date_q.split() if len(tok) > 2):
                        continue

            filtered.append(item)

        if not filtered and (query or date_q):
            alts = self._nearest_open_slots(
                doctor_id=resolved_doc_id,
                target_date=target_date,
                target_time=target_time,
                limit=max(3, limit),
            )
            payload: dict[str, Any] = {
                "exact_match": False,
                "waitlist_eligible": False,
                "slots": alts[:limit],
                "alternatives": alts[:3],
                "message": "No exact open slot for that request; returning nearest open alternatives instead.",
            }
            if resolved_doc_id in self._MD_DOCTOR_IDS:
                other_md = "DOC-SHARMA" if resolved_doc_id == "DOC-MEHTA" else "DOC-MEHTA"
                payload["same_doctor_next"] = [a for a in alts if a["doctor_id"] == resolved_doc_id]
                payload["other_md_slots"] = [a for a in alts if a["doctor_id"] == other_md]
                payload["message"] = (
                    "Requested MD time is unavailable; returning both this doctor's next available slot "
                    "and open slots with our other General Physician (MD)."
                )
            elif resolved_doc_id == "DOC-NAIR":
                payload["waitlist_eligible"] = True
                payload["requested_doctor_id"] = resolved_doc_id
                payload["requested_date"] = target_date or date_q
                payload["message"] = (
                    "No open specialist slots match that requested day; returning nearest alternatives "
                    "and marking waitlist_eligible=true so you can offer a Priority Callback / Waitlist."
                )
            return payload

        return {"exact_match": True, "waitlist_eligible": False, "slots": filtered[:limit]}

    def parse_caller_utterance(self, utterance: str) -> dict[str, Any]:
        """Parse multilingual caller query and resolve date/doctor/time against live DB slot dates."""
        all_dates = [
            r["start_iso"]
            for r in self.conn.execute("SELECT DISTINCT start_iso FROM slots ORDER BY start_iso ASC").fetchall()
        ]
        return parse_caller_query(utterance, available_start_isos=all_dates)

    def get_verified_patient_id(self, session_token: str | None) -> str | None:
        """Return verified_patient_id bound server-side to session_token, or None if unverified."""
        if not session_token:
            return None
        with db_lock(self.conn):
            row = self.conn.execute(
                "SELECT verified_patient_id FROM call_sessions WHERE session_token = ?",
                (session_token,),
            ).fetchone()
        pid = row["verified_patient_id"] if row else None
        return str(pid) if pid else None

    def list_session_appointments(self, session_token: str | None) -> list[dict[str, Any]]:
        """Return appointments strictly scoped to the verified caller's patient_id (empty if unverified)."""
        patient_id = self.get_verified_patient_id(session_token)
        if not patient_id:
            return []
        with db_lock(self.conn):
            rows = self.conn.execute(
                """
                SELECT a.id, a.patient_id, p.name AS patient_name, d.name AS doctor_name,
                       a.service_type, a.slot_id, s.start_iso, s.date_label, s.time_label,
                       a.status, a.created_at, a.updated_at
                FROM appointments a
                JOIN patients p ON p.id = a.patient_id
                JOIN doctors d ON d.id = a.doctor_id
                JOIN slots s ON s.id = a.slot_id
                WHERE a.patient_id = ?
                ORDER BY s.start_iso ASC, a.updated_at DESC
                LIMIT 50
                """,
                (patient_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_my_appointments(self, session_token: str) -> dict[str, Any]:
        """List appointments exclusively for the server-verified patient."""
        patient_id, err = self._require_verified_patient(session_token)
        if err:
            return err

        with db_lock(self.conn):
            rows = self.conn.execute(
                """
                SELECT a.id AS appointment_id, a.patient_id, a.status, a.service_type, a.slot_id,
                       d.name AS doctor_name, d.fee_inr, s.date_label, s.time_label, s.start_iso,
                       a.notes, a.created_at, a.updated_at
                FROM appointments a
                JOIN doctors d ON d.id = a.doctor_id
                JOIN slots s ON s.id = a.slot_id
                WHERE a.patient_id = ? AND a.status = 'BOOKED'
                ORDER BY s.start_iso ASC
                """,
                (patient_id,),
            ).fetchall()
        return {
            "ok": True,
            "patient_id": patient_id,
            "appointments": [dict(r) for r in rows],
        }

    # ------------------------------------------------------------------
    # Transactional Mutations + Idempotency + Fault Recovery
    # ------------------------------------------------------------------
    def _check_idempotency(self, idempotency_key: str) -> dict[str, Any] | None:
        if not idempotency_key:
            return None
        row = self.conn.execute(
            "SELECT status, result_json FROM idempotency_ops WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if row and row["status"] == "COMMITTED":
            receipt = json.loads(row["result_json"])
            receipt["idempotent_replay"] = True
            return receipt
        return None

    def book_appointment(
        self,
        session_token: str,
        slot_id: str,
        confirmed: bool,
        idempotency_key: str,
        notes: str = "",
    ) -> dict[str, Any]:
        """Book an opaque slot_id atomically after caller verification and explicit confirmation."""
        patient_id, err = self._require_verified_patient(session_token)
        if err:
            return err
        if not confirmed:
            return {
                "ok": False,
                "db_verified": False,
                "error": "CONFIRMATION_REQUIRED",
                "message": "Read back doctor, date, and time and get explicit caller confirmation before booking.",
            }

        clean_slot_id = str(slot_id or "").strip()
        clean_idem = str(idempotency_key or "").strip()
        if not clean_slot_id or len(clean_slot_id) > 64 or not clean_idem or len(clean_idem) > 96:
            return {
                "ok": False,
                "db_verified": False,
                "error": "INVALID_INPUT",
                "message": "Malformed slot_id or idempotency_key.",
            }
        clean_notes = str(notes or "")[:300]

        replay = self._check_idempotency(clean_idem)
        if replay:
            return replay

        try:
            with immediate_tx(self.conn):
                slot = self.conn.execute(
                    """
                    SELECT s.*, d.name AS doctor_name, d.fee_inr
                    FROM slots s
                    JOIN doctors d ON d.id = s.doctor_id
                    WHERE s.id = ?
                    """,
                    (clean_slot_id,),
                ).fetchone()

                if not slot:
                    return {
                        "ok": False,
                        "db_verified": False,
                        "error": "INVALID_SLOT_ID",
                        "message": "That slot reference does not exist.",
                        "alternatives": self._nearest_open_slots(limit=3),
                    }

                if self.chaos.consume_slot_race() or slot["status"] != "OPEN":
                    if slot["status"] == "OPEN":
                        # Mark slot taken to faithfully mirror an external concurrent booking.
                        self.conn.execute("UPDATE slots SET status = 'BLOCKED' WHERE id = ?", (clean_slot_id,))
                    alts = self._nearest_open_slots(
                        doctor_id=slot["doctor_id"],
                        exclude_slot_id=clean_slot_id,
                        target_date=str(slot["start_iso"])[:10] if slot["start_iso"] else None,
                        target_time=clean_slot_id.rsplit("-", 1)[-1] if "-" in clean_slot_id else None,
                        limit=3,
                    )
                    log_call_event(
                        self.conn,
                        session_token,
                        "slot_conflict",
                        {"slot_id": clean_slot_id, "alternatives": [a["slot_id"] for a in alts]},
                    )
                    return {
                        "ok": False,
                        "db_verified": False,
                        "error": "SLOT_TAKEN",
                        "message": f"Slot {slot['date_label']} at {slot['time_label']} was just taken before commit.",
                        "alternatives": alts,
                    }

                booking_id = f"APT-{uuid.uuid4().hex[:6].upper()}"
                now = now_ist_iso()
                cur = self.conn.execute(
                    "UPDATE slots SET status = 'BOOKED' WHERE id = ? AND status = 'OPEN'",
                    (clean_slot_id,),
                )
                if cur.rowcount != 1:
                    raise sqlite3.IntegrityError("Concurrent slot update conflict")
                self.conn.execute(
                    """
                    INSERT INTO appointments
                    (id, patient_id, doctor_id, slot_id, service_type, status, notes, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 'BOOKED', ?, ?, ?)
                    """,
                    (
                        booking_id,
                        patient_id,
                        slot["doctor_id"],
                        clean_slot_id,
                        slot["service_type"],
                        clean_notes,
                        now,
                        now,
                    ),
                )
                receipt = {
                    "ok": True,
                    "db_verified": True,
                    "operation": "book",
                    "booking_id": booking_id,
                    "patient_id": patient_id,
                    "doctor_name": slot["doctor_name"],
                    "service_type": slot["service_type"],
                    "fee_inr": slot["fee_inr"],
                    "slot_id": clean_slot_id,
                    "date_label": slot["date_label"],
                    "time_label": slot["time_label"],
                    "status": "BOOKED",
                }
                self.conn.execute(
                    """
                    INSERT INTO idempotency_ops (idempotency_key, session_token, operation, status, result_json, created_at)
                    VALUES (?, ?, 'book', 'COMMITTED', ?, ?)
                    """,
                    (clean_idem, session_token, json.dumps(receipt), now),
                )
        except sqlite3.IntegrityError:
            alts = self._nearest_open_slots(limit=3)
            return {
                "ok": False,
                "db_verified": False,
                "error": "SLOT_TAKEN",
                "message": "Slot conflict detected by database unique constraint.",
                "alternatives": alts,
            }

        if self.chaos.consume_timeout():
            log_call_event(
                self.conn,
                session_token,
                "timeout_unknown",
                {"operation": "book", "idempotency_key": clean_idem},
            )
            return {
                "ok": False,
                "db_verified": False,
                "error": "TIMEOUT_UNKNOWN",
                "idempotency_key": clean_idem,
                "message": (
                    "The booking API timed out before returning a confirmation. "
                    "Do NOT claim success and do NOT retry blindly; call get_operation_status with this idempotency_key."
                ),
            }

        log_call_event(self.conn, session_token, "db_verified", receipt)
        return receipt

    def reschedule_appointment(
        self,
        session_token: str,
        appointment_id: str,
        new_slot_id: str,
        confirmed: bool,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Atomically move an existing verified appointment to new_slot_id, preserving old on failure."""
        patient_id, err = self._require_verified_patient(session_token)
        if err:
            return err
        if not confirmed:
            return {
                "ok": False,
                "db_verified": False,
                "error": "CONFIRMATION_REQUIRED",
                "message": "Read back the new date/time and get explicit caller confirmation first.",
            }

        clean_appt_id = str(appointment_id or "").strip().upper()
        clean_new_slot = str(new_slot_id or "").strip()
        clean_idem = str(idempotency_key or "").strip()
        if (
            not clean_appt_id
            or len(clean_appt_id) > 64
            or not clean_new_slot
            or len(clean_new_slot) > 64
            or not clean_idem
            or len(clean_idem) > 96
        ):
            return {
                "ok": False,
                "db_verified": False,
                "error": "INVALID_INPUT",
                "message": "Malformed appointment_id, new_slot_id, or idempotency_key.",
            }

        replay = self._check_idempotency(clean_idem)
        if replay:
            return replay

        try:
            with immediate_tx(self.conn):
                appt = self.conn.execute(
                    "SELECT * FROM appointments WHERE id = ?",
                    (clean_appt_id,),
                ).fetchone()
                if not appt:
                    return {"ok": False, "db_verified": False, "error": "NOT_FOUND", "message": "Appointment not found."}
                if appt["patient_id"] != patient_id:
                    log_call_event(
                        self.conn,
                        session_token,
                        "security_denied",
                        {"attempted_appointment": clean_appt_id, "verified_patient": patient_id},
                    )
                    return {
                        "ok": False,
                        "db_verified": False,
                        "error": "FORBIDDEN_OTHER_PATIENT",
                        "message": "Access denied: that appointment belongs to another patient.",
                    }
                if appt["status"] != "BOOKED":
                    return {
                        "ok": False,
                        "db_verified": False,
                        "error": "NOT_ACTIVE",
                        "message": f"Appointment {clean_appt_id} is currently {appt['status']} and cannot be rescheduled.",
                    }

                new_slot = self.conn.execute(
                    """
                    SELECT s.*, d.name AS doctor_name, d.fee_inr
                    FROM slots s
                    JOIN doctors d ON d.id = s.doctor_id
                    WHERE s.id = ?
                    """,
                    (clean_new_slot,),
                ).fetchone()

                if not new_slot:
                    return {
                        "ok": False,
                        "db_verified": False,
                        "error": "INVALID_SLOT_ID",
                        "message": "Requested replacement slot does not exist; existing appointment remains unchanged.",
                        "alternatives": self._nearest_open_slots(doctor_id=appt["doctor_id"], limit=3),
                    }

                if self.chaos.consume_slot_race() or new_slot["status"] != "OPEN":
                    if new_slot["status"] == "OPEN":
                        self.conn.execute("UPDATE slots SET status = 'BLOCKED' WHERE id = ?", (clean_new_slot,))
                    alts = self._nearest_open_slots(
                        doctor_id=new_slot["doctor_id"],
                        exclude_slot_id=clean_new_slot,
                        limit=3,
                    )
                    return {
                        "ok": False,
                        "db_verified": False,
                        "error": "SLOT_TAKEN",
                        "message": "The requested new slot became unavailable. Your original appointment is still intact.",
                        "preserved_appointment_id": clean_appt_id,
                        "alternatives": alts,
                    }

                old_slot_id = appt["slot_id"]
                now = now_ist_iso()
                self.conn.execute("UPDATE slots SET status = 'OPEN' WHERE id = ?", (old_slot_id,))
                cur = self.conn.execute(
                    "UPDATE slots SET status = 'BOOKED' WHERE id = ? AND status = 'OPEN'",
                    (clean_new_slot,),
                )
                if cur.rowcount != 1:
                    raise sqlite3.IntegrityError("Concurrent replacement slot conflict")
                self.conn.execute(
                    """
                    UPDATE appointments
                    SET slot_id = ?, doctor_id = ?, service_type = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (clean_new_slot, new_slot["doctor_id"], new_slot["service_type"], now, clean_appt_id),
                )
                receipt = {
                    "ok": True,
                    "db_verified": True,
                    "operation": "reschedule",
                    "booking_id": clean_appt_id,
                    "patient_id": patient_id,
                    "doctor_name": new_slot["doctor_name"],
                    "service_type": new_slot["service_type"],
                    "previous_slot_id": old_slot_id,
                    "slot_id": clean_new_slot,
                    "date_label": new_slot["date_label"],
                    "time_label": new_slot["time_label"],
                    "status": "BOOKED",
                }
                self.conn.execute(
                    """
                    INSERT INTO idempotency_ops (idempotency_key, session_token, operation, status, result_json, created_at)
                    VALUES (?, ?, 'reschedule', 'COMMITTED', ?, ?)
                    """,
                    (clean_idem, session_token, json.dumps(receipt), now),
                )
        except sqlite3.IntegrityError:
            alts = self._nearest_open_slots(limit=3)
            return {
                "ok": False,
                "db_verified": False,
                "error": "SLOT_TAKEN",
                "message": "The requested new slot became unavailable before save. Your original appointment is still intact.",
                "preserved_appointment_id": clean_appt_id,
                "alternatives": alts,
            }

        if self.chaos.consume_timeout():
            log_call_event(
                self.conn,
                session_token,
                "timeout_unknown",
                {"operation": "reschedule", "idempotency_key": clean_idem},
            )
            return {
                "ok": False,
                "db_verified": False,
                "error": "TIMEOUT_UNKNOWN",
                "idempotency_key": clean_idem,
                "message": "Reschedule request timed out; call get_operation_status before retrying.",
            }

        log_call_event(self.conn, session_token, "db_verified", receipt)
        return receipt

    def cancel_appointment(
        self,
        session_token: str,
        appointment_id: str,
        confirmed: bool,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Cancel a verified caller's appointment after explicit confirmation."""
        patient_id, err = self._require_verified_patient(session_token)
        if err:
            return err
        if not confirmed:
            return {
                "ok": False,
                "db_verified": False,
                "error": "CONFIRMATION_REQUIRED",
                "message": "Read back the appointment details and get explicit confirmation before cancelling.",
            }

        clean_appt_id = str(appointment_id or "").strip().upper()
        clean_idem = str(idempotency_key or "").strip()
        if not clean_appt_id or len(clean_appt_id) > 64 or not clean_idem or len(clean_idem) > 96:
            return {
                "ok": False,
                "db_verified": False,
                "error": "INVALID_INPUT",
                "message": "Malformed appointment_id or idempotency_key.",
            }

        replay = self._check_idempotency(clean_idem)
        if replay:
            return replay
        with immediate_tx(self.conn):
            appt = self.conn.execute(
                """
                SELECT a.*, s.date_label, s.time_label, d.name AS doctor_name
                FROM appointments a
                JOIN slots s ON s.id = a.slot_id
                JOIN doctors d ON d.id = a.doctor_id
                WHERE a.id = ?
                """,
                (clean_appt_id,),
            ).fetchone()
            if not appt:
                return {"ok": False, "db_verified": False, "error": "NOT_FOUND", "message": "Appointment not found."}
            if appt["patient_id"] != patient_id:
                log_call_event(
                    self.conn,
                    session_token,
                    "security_denied",
                    {"attempted_appointment": clean_appt_id, "verified_patient": patient_id},
                )
                return {
                    "ok": False,
                    "db_verified": False,
                    "error": "FORBIDDEN_OTHER_PATIENT",
                    "message": "Access denied: that appointment belongs to another patient.",
                }
            if appt["status"] == "CANCELLED":
                return {
                    "ok": True,
                    "db_verified": True,
                    "operation": "cancel",
                    "booking_id": clean_appt_id,
                    "status": "CANCELLED",
                    "message": "Appointment was already cancelled.",
                }

            now = now_ist_iso()
            self.conn.execute(
                "UPDATE appointments SET status = 'CANCELLED', updated_at = ? WHERE id = ?",
                (now, clean_appt_id),
            )
            self.conn.execute("UPDATE slots SET status = 'OPEN' WHERE id = ?", (appt["slot_id"],))
            receipt = {
                "ok": True,
                "db_verified": True,
                "operation": "cancel",
                "booking_id": clean_appt_id,
                "patient_id": patient_id,
                "doctor_name": appt["doctor_name"],
                "date_label": appt["date_label"],
                "time_label": appt["time_label"],
                "status": "CANCELLED",
            }
            self.conn.execute(
                """
                INSERT INTO idempotency_ops (idempotency_key, session_token, operation, status, result_json, created_at)
                VALUES (?, ?, 'cancel', 'COMMITTED', ?, ?)
                """,
                (clean_idem, session_token, json.dumps(receipt), now),
            )

        if self.chaos.consume_timeout():
            log_call_event(
                self.conn,
                session_token,
                "timeout_unknown",
                {"operation": "cancel", "idempotency_key": clean_idem},
            )
            return {
                "ok": False,
                "db_verified": False,
                "error": "TIMEOUT_UNKNOWN",
                "idempotency_key": clean_idem,
                "message": "Cancellation request timed out; call get_operation_status before retrying.",
            }

        log_call_event(self.conn, session_token, "db_verified", receipt)
        return receipt

    def get_operation_status(self, session_token: str, idempotency_key: str) -> dict[str, Any]:
        """Reconcile an UNKNOWN timeout by checking committed DB operation + live appointment state."""
        clean_idem = str(idempotency_key or "").strip()
        with db_lock(self.conn):
            op = self.conn.execute(
                "SELECT * FROM idempotency_ops WHERE idempotency_key = ? AND session_token = ?",
                (clean_idem, session_token),
            ).fetchone()
            if not op:
                return {
                    "reconciled": True,
                    "committed": False,
                    "db_verified": False,
                    "message": "No committed write found for this request; safe to inform caller it did not go through.",
                }

            receipt = json.loads(op["result_json"])
            appt = self.conn.execute(
                "SELECT id, status, slot_id FROM appointments WHERE id = ?",
                (receipt.get("booking_id"),),
            ).fetchone()
        slot_matches = True if "slot_id" not in receipt else bool(appt and appt["slot_id"] == receipt.get("slot_id"))
        verified_live = bool(appt and appt["status"] == receipt.get("status") and slot_matches)
        receipt["reconciled"] = True
        receipt["committed"] = verified_live
        receipt["db_verified"] = verified_live
        log_call_event(self.conn, session_token, "reconciled", receipt)
        return receipt

    # ------------------------------------------------------------------
    # Human Handoff & Callback Fallback
    # ------------------------------------------------------------------
    def create_handoff_ticket(
        self,
        session_token: str,
        reason: str,
        intent: str,
        summary_points: list[str],
        preferred_doctor: str = "",
        caller_phone: str = "",
        preferred_date: str = "",
        source: str | None = None,
    ) -> dict[str, Any]:
        """Escalate call or log a priority waitlist / fallback callback ticket cleanly in SQLite."""
        sess = self._get_session(session_token)
        patient_id = sess["verified_patient_id"]
        patient_verified = bool(patient_id)
        ticket_id = f"TCK-{uuid.uuid4().hex[:5].upper()}"
        now = now_ist_iso()

        patient_name = None
        patient_db_phone = ""
        if patient_id:
            with db_lock(self.conn):
                row = self.conn.execute("SELECT name, phone FROM patients WHERE id = ?", (patient_id,)).fetchone()
            if row:
                patient_name = row["name"]
                patient_db_phone = row["phone"] or ""

        norm_phone = self._normalize_phone(caller_phone) if caller_phone else patient_db_phone
        intent_clean = intent.strip().lower()
        is_waitlist = intent_clean in ("specialist_waitlist", "priority_callback", "waitlist")
        is_llm_fallback = intent_clean in ("llm_fallback_callback", "llm_fallback", "safe_mode_fallback")
        resolved_source = (
            source.strip().upper()
            if source and source.strip().upper() in ("WAITLIST", "LLM_FALLBACK", "ESCALATION")
            else ("WAITLIST" if is_waitlist else ("LLM_FALLBACK" if is_llm_fallback else "ESCALATION"))
        )
        resolved_doc_id = (parse_doctor_id(preferred_doctor) if preferred_doctor else None) or (
            "DOC-NAIR" if is_waitlist else "DOC-MEHTA"
        )

        with db_lock(self.conn):
            recent_events = self.conn.execute(
                """
                SELECT event_type, payload_json
                FROM call_events
                WHERE session_token = ? AND event_type IN ('db_verified', 'slot_conflict', 'timeout_unknown', 'security_denied', 'kb_lookup')
                ORDER BY id DESC
                LIMIT 5
                """,
                (session_token,),
            ).fetchall()

        summary_payload: dict[str, Any] = {
            "patient_verified": patient_verified,
            "patient_name": patient_name or "Unverified caller",
            "intent": intent,
            "reason": reason,
            "source": resolved_source,
            "doctor_id": resolved_doc_id,
            "summary_points": summary_points[:4],
            "recent_tool_outcomes": [
                {"event": r["event_type"], "data": json.loads(r["payload_json"])}
                for r in recent_events
            ],
        }
        if preferred_doctor:
            summary_payload["preferred_doctor"] = preferred_doctor[:80]
        if norm_phone:
            summary_payload["caller_phone"] = norm_phone
        if preferred_date:
            summary_payload["preferred_date"] = preferred_date[:64]

        is_offline = self.chaos.operator_offline
        status = "CALLBACK_TICKET" if (is_offline or is_waitlist or is_llm_fallback) else "PENDING"
        session_status = "CALLBACK_PENDING" if status == "CALLBACK_TICKET" else "HANDED_OFF"

        with immediate_tx(self.conn):
            self.conn.execute(
                """
                INSERT INTO handoff_tickets
                (id, session_token, patient_id, patient_verified, intent, reason, summary_json, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ticket_id,
                    session_token,
                    patient_id,
                    1 if patient_verified else 0,
                    intent,
                    reason,
                    json.dumps(summary_payload),
                    status,
                    now,
                ),
            )
            self.conn.execute(
                """
                INSERT INTO callback_tickets (
                    ticket_id, session_token, patient_id, patient_phone, patient_name,
                    doctor_id, reason, status, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
                """,
                (
                    ticket_id,
                    session_token,
                    patient_id,
                    norm_phone or "Not provided",
                    patient_name or "Unverified caller",
                    resolved_doc_id,
                    reason[:240],
                    resolved_source,
                    now,
                ),
            )
            self.conn.execute(
                "UPDATE call_sessions SET status = ?, resolved = 1, resolution_type = ? WHERE session_token = ?",
                (session_status, status, session_token),
            )

        event_payload = {
            "ticket_id": ticket_id,
            "status": status,
            "transferred": False,
            "waitlist_logged": is_waitlist,
            "summary": summary_payload,
        }
        log_call_event(self.conn, session_token, "handoff", event_payload)

        if status == "CALLBACK_TICKET":
            msg = (
                f"Priority waitlist callback ticket {ticket_id} logged in clinic records."
                if is_waitlist
                else (
                    f"Desk operator is currently unavailable. Created callback ticket {ticket_id}. "
                    "Inform the caller honestly that a callback ticket was logged—do NOT claim live transfer."
                )
            )
            return {
                "ok": True,
                "transferred": False,
                "waitlist_logged": is_waitlist,
                "ticket_id": ticket_id,
                "status": "CALLBACK_TICKET",
                "message": msg,
            }

        return {
            "ok": True,
            "transferred": False,
            "ticket_id": ticket_id,
            "status": "PENDING",
            "message": (
                f"Escalation request {ticket_id} sent to human desk with summary. "
                "Wait for operator acceptance or inform caller the desk has received their summary and is joining."
            ),
        }

    def accept_handoff(self, ticket_id: str, operator_name: str = "Desk Operator") -> dict[str, Any]:
        """Operator accepts an active handoff request and joins the call."""
        with immediate_tx(self.conn):
            row = self.conn.execute("SELECT * FROM handoff_tickets WHERE id = ?", (ticket_id,)).fetchone()
            if not row:
                return {"ok": False, "error": "NOT_FOUND"}
            now = now_ist_iso()
            self.conn.execute(
                "UPDATE handoff_tickets SET status = 'ACCEPTED', operator_name = ?, accepted_at = ? WHERE id = ?",
                (operator_name, now, ticket_id),
            )
            self.conn.execute(
                "UPDATE call_sessions SET status = 'HANDED_OFF', resolved = 1, resolution_type = 'LIVE_HANDOFF' WHERE session_token = ?",
                (row["session_token"],),
            )
        log_call_event(
            self.conn,
            row["session_token"],
            "handoff_accepted",
            {"ticket_id": ticket_id, "operator_name": operator_name},
        )
        return {"ok": True, "ticket_id": ticket_id, "status": "ACCEPTED", "operator_name": operator_name}
