"""Deterministic business services, ownership enforcement, idempotency, and fault injection."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Any

from backend.db import immediate_tx, log_call_event, now_ist_iso, seed_demo_session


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


HINGLISH_SYNONYMS: dict[str, list[str]] = {
    "samay": ["hours", "opening", "time"],
    "khula": ["open", "hours"],
    "khulta": ["open", "hours"],
    "baje": ["hours", "am", "pm"],
    "band": ["closed", "sunday"],
    "ravivar": ["sunday"],
    "sunday": ["sunday", "hours"],
    "kahan": ["location", "address"],
    "jagah": ["location", "address"],
    "pata": ["address", "location"],
    "parking": ["parking"],
    "fees": ["fee", "services", "rs"],
    "fee": ["fee", "services", "rs"],
    "paisa": ["fee", "payment", "upi"],
    "paise": ["fee", "payment", "upi"],
    "kharcha": ["fee", "services"],
    "fasting": ["fasting", "blood", "panel"],
    "khana": ["fasting", "water"],
    "bhookhe": ["fasting"],
    "blood": ["blood", "panel", "report"],
    "report": ["report", "reports", "hours"],
    "cancel": ["cancellation", "cancelled"],
    "radd": ["cancellation"],
    "reschedule": ["rescheduling", "rescheduled"],
    "badalna": ["rescheduling"],
    "insurance": ["insurance", "cashless"],
    "emergency": ["emergency", "108"],
    "doctor": ["physician", "dentist", "diagnostics"],
}

STOPWORDS = {
    "what", "when", "where", "which", "are", "the", "is", "your", "you", "for", "and",
    "with", "can", "hai", "kya", "kab", "ke", "ka", "ki", "ko", "me", "mein", "how",
    "much", "does", "do", "there", "clinic", "apex", "care", "please", "tell", "about",
    "vasai", "offer", "provide", "available", "have", "has", "get", "take", "need",
    "want", "give", "make", "help", "know", "say", "check", "would", "could", "should",
    "stay", "aapka", "se", "pehle", "aur", "rehta", "sakte", "hain", "ko",
}


class ClinicService:
    """Single source of truth for identity, knowledge, booking, and handoff workflows."""

    def __init__(self, conn: sqlite3.Connection, chaos: ChaosState | None = None) -> None:
        self.conn = conn
        self.chaos = chaos or ChaosState()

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
    ) -> None:
        with immediate_tx(self.conn):
            self.conn.execute(
                """
                INSERT OR IGNORE INTO call_sessions
                (session_token, room_name, caller_label, speech_provider, llm_provider, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (session_token, room_name, caller_label, speech_provider, llm_provider, now_ist_iso()),
            )

    def _get_session(self, session_token: str) -> sqlite3.Row:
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

    def verify_caller(self, session_token: str, phone: str, pin: str) -> dict[str, Any]:
        """Authenticate caller by phone + 4-digit PIN and bind identity server-side."""
        self._get_session(session_token)
        norm_phone = self._normalize_phone(phone)
        clean_pin = re.sub(r"\D", "", pin or "")
        patient = self.conn.execute(
            "SELECT id, name, phone, pin FROM patients WHERE phone = ?",
            (norm_phone,),
        ).fetchone()

        if not patient or patient["pin"] != clean_pin:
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
    # Grounded Knowledge Base (SQLite FTS5 + Explicit Abstention)
    # ------------------------------------------------------------------
    def search_business_facts(self, query: str, session_token: str | None = None) -> dict[str, Any]:
        """Search approved clinic KB facts. Returns matched=False when unsupported."""
        bounded_query = (query or "")[:300]
        raw_tokens = re.findall(r"[a-zA-Z0-9]+", bounded_query.lower())
        expanded: list[str] = []
        for tok in raw_tokens:
            if tok in STOPWORDS or len(tok) < 2:
                continue
            expanded.append(tok)
            if tok in HINGLISH_SYNONYMS:
                expanded.extend(HINGLISH_SYNONYMS[tok])

        # Deduplicate while preserving order
        terms = list(dict.fromkeys(expanded))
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
        fts_expr = " OR ".join(f'"{t}"*' for t in terms[:8])
        rows = self.conn.execute(
            """
            SELECT f.source_id, f.category, f.title, f.content, bm25(kb_fts) AS rank
            FROM kb_fts
            JOIN kb_facts f ON f.source_id = kb_fts.source_id
            WHERE f.active = 1 AND kb_fts MATCH ?
            ORDER BY rank
            LIMIT 3
            """,
            (fts_expr,),
        ).fetchall()

        # Verify actual token overlap so spurious single-word hits don't hallucinate relevance.
        raw_content_terms = [t for t in raw_tokens if t not in STOPWORDS and len(t) >= 2]
        min_required = 1 if len(raw_content_terms) <= 2 else max(2, int(0.35 * len(raw_content_terms) + 0.5))
        scored_facts: list[dict[str, Any]] = []
        for row in rows:
            haystack = f"{row['title']} {row['content']}".lower()
            overlap = sum(1 for t in terms if t in haystack)
            if overlap >= min_required:
                scored_facts.append(
                    {
                        "source_id": row["source_id"],
                        "category": row["category"],
                        "title": row["title"],
                        "snippet": row["content"],
                        "overlap": overlap,
                    }
                )

        if not scored_facts:
            result = {
                "matched": False,
                "facts": [],
                "message": "No verified clinic information found for this query. Abstain and offer desk escalation.",
            }
            if session_token:
                log_call_event(self.conn, session_token, "kb_lookup", {"query": query, "matched": False})
            return result

        scored_facts.sort(key=lambda item: item["overlap"], reverse=True)
        top = scored_facts[:2]
        if session_token:
            log_call_event(
                self.conn,
                session_token,
                "kb_lookup",
                {"query": query, "matched": True, "source_ids": [f["source_id"] for f in top]},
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
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        clauses = ["s.status = 'OPEN'"]
        params: list[Any] = []
        if doctor_id:
            clauses.append("s.doctor_id = ?")
            params.append(doctor_id)
        if service_type:
            clauses.append("LOWER(s.service_type) LIKE ?")
            params.append(f"%{service_type.lower()}%")
        if exclude_slot_id:
            clauses.append("s.id != ?")
            params.append(exclude_slot_id)

        sql = f"""
            SELECT s.id AS slot_id, s.doctor_id, d.name AS doctor_name, d.fee_inr,
                   s.service_type, s.start_iso, s.date_label, s.time_label, s.display_label
            FROM slots s
            JOIN doctors d ON d.id = s.doctor_id
            WHERE {' AND '.join(clauses)}
            ORDER BY s.start_iso ASC
            LIMIT ?
        """
        params.append(limit)
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def list_available_slots(
        self,
        service_or_doctor: str = "",
        date_hint: str = "",
        limit: int = 6,
    ) -> dict[str, Any]:
        """Return opaque slot references and local IST labels for available slots."""
        query = (service_or_doctor or "").strip().lower()
        date_q = (date_hint or "").strip().lower()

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

        filtered: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            doc_blob = f"{r['doctor_name']} {r['specialty']} {r['service_type']} {r['doctor_id']}".lower()
            date_blob = f"{r['date_label']} {r['time_label']} {r['start_iso']}".lower()

            if query and not any(tok in doc_blob for tok in query.split() if len(tok) > 2):
                continue
            if date_q and not any(tok in date_blob for tok in date_q.split() if len(tok) > 2):
                continue
            filtered.append(item)

        if not filtered and (query or date_q):
            # Fall back to nearest open slots while signaling no exact match on filter.
            return {
                "exact_match": False,
                "slots": [dict(r) for r in rows[:limit]],
                "message": "No exact match for that filter; returning nearest open slots instead.",
            }

        return {"exact_match": True, "slots": filtered[:limit]}

    def list_my_appointments(self, session_token: str) -> dict[str, Any]:
        """List appointments exclusively for the server-verified patient."""
        patient_id, err = self._require_verified_patient(session_token)
        if err:
            return err

        rows = self.conn.execute(
            """
            SELECT a.id AS appointment_id, a.status, a.service_type, a.slot_id,
                   d.name AS doctor_name, d.fee_inr, s.date_label, s.time_label, s.start_iso, a.notes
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

        replay = self._check_idempotency(idempotency_key)
        if replay:
            return replay

        clean_slot_id = (slot_id or "").strip()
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
                self.conn.execute(
                    "UPDATE slots SET status = 'BOOKED' WHERE id = ? AND status = 'OPEN'",
                    (clean_slot_id,),
                )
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
                        notes or "",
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
                    (idempotency_key, session_token, json.dumps(receipt), now),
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
                {"operation": "book", "idempotency_key": idempotency_key},
            )
            return {
                "ok": False,
                "db_verified": False,
                "error": "TIMEOUT_UNKNOWN",
                "idempotency_key": idempotency_key,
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

        replay = self._check_idempotency(idempotency_key)
        if replay:
            return replay

        clean_appt_id = (appointment_id or "").strip().upper()
        clean_new_slot = (new_slot_id or "").strip()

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
            self.conn.execute("UPDATE slots SET status = 'BOOKED' WHERE id = ?", (clean_new_slot,))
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
                (idempotency_key, session_token, json.dumps(receipt), now),
            )

        if self.chaos.consume_timeout():
            log_call_event(
                self.conn,
                session_token,
                "timeout_unknown",
                {"operation": "reschedule", "idempotency_key": idempotency_key},
            )
            return {
                "ok": False,
                "db_verified": False,
                "error": "TIMEOUT_UNKNOWN",
                "idempotency_key": idempotency_key,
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

        replay = self._check_idempotency(idempotency_key)
        if replay:
            return replay

        clean_appt_id = (appointment_id or "").strip().upper()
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
                (idempotency_key, session_token, json.dumps(receipt), now),
            )

        if self.chaos.consume_timeout():
            log_call_event(
                self.conn,
                session_token,
                "timeout_unknown",
                {"operation": "cancel", "idempotency_key": idempotency_key},
            )
            return {
                "ok": False,
                "db_verified": False,
                "error": "TIMEOUT_UNKNOWN",
                "idempotency_key": idempotency_key,
                "message": "Cancellation request timed out; call get_operation_status before retrying.",
            }

        log_call_event(self.conn, session_token, "db_verified", receipt)
        return receipt

    def get_operation_status(self, session_token: str, idempotency_key: str) -> dict[str, Any]:
        """Reconcile an UNKNOWN timeout by checking committed DB operation + live appointment state."""
        op = self.conn.execute(
            "SELECT * FROM idempotency_ops WHERE idempotency_key = ? AND session_token = ?",
            (idempotency_key, session_token),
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
        verified_live = bool(appt and appt["status"] == receipt.get("status"))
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
    ) -> dict[str, Any]:
        """Escalate call with structured context; falls back honestly to callback ticket if operator offline."""
        sess = self._get_session(session_token)
        patient_id = sess["verified_patient_id"]
        patient_verified = bool(patient_id)
        ticket_id = f"TCK-{uuid.uuid4().hex[:5].upper()}"
        now = now_ist_iso()

        patient_name = None
        if patient_id:
            row = self.conn.execute("SELECT name FROM patients WHERE id = ?", (patient_id,)).fetchone()
            patient_name = row["name"] if row else None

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

        summary_payload = {
            "patient_verified": patient_verified,
            "patient_name": patient_name or "Unverified caller",
            "intent": intent,
            "reason": reason,
            "summary_points": summary_points[:4],
            "recent_tool_outcomes": [
                {"event": r["event_type"], "data": json.loads(r["payload_json"])}
                for r in recent_events
            ],
        }

        is_offline = self.chaos.operator_offline
        status = "CALLBACK_TICKET" if is_offline else "PENDING"
        session_status = "CALLBACK_PENDING" if is_offline else "HANDED_OFF"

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
                "UPDATE call_sessions SET status = ?, resolved = 1, resolution_type = ? WHERE session_token = ?",
                (session_status, status, session_token),
            )

        event_payload = {
            "ticket_id": ticket_id,
            "status": status,
            "transferred": False,
            "summary": summary_payload,
        }
        log_call_event(self.conn, session_token, "handoff", event_payload)

        if is_offline:
            return {
                "ok": True,
                "transferred": False,
                "ticket_id": ticket_id,
                "status": "CALLBACK_TICKET",
                "message": (
                    f"Desk operator is currently unavailable. Created callback ticket {ticket_id}. "
                    "Inform the caller honestly that a callback ticket was logged—do NOT claim live transfer."
                ),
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
