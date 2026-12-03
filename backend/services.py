"""Deterministic business services, ownership enforcement, idempotency, and fault injection."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Any

from backend.db import immediate_tx, log_call_event, now_ist_iso, seed_demo_session, verify_pin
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
        patient = self.conn.execute(
            "SELECT id, name, phone, pin FROM patients WHERE phone = ?",
            (norm_phone,),
        ).fetchone()

        if not patient or not verify_pin(patient["pin"], clean_pin):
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
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        if exclude_slot_id:
            seen_ids.add(exclude_slot_id)

        def _fetch(doc_filter: str | None, svc_filter: str | None, take: int) -> list[dict[str, Any]]:
            clauses = ["s.status = 'OPEN'"]
            params: list[Any] = []
            if doc_filter:
                clauses.append("s.doctor_id = ?")
                params.append(doc_filter)
            if svc_filter:
                clauses.append("LOWER(s.service_type) LIKE ?")
                params.append(f"%{svc_filter.lower()}%")
            if seen_ids:
                placeholders = ",".join("?" for _ in seen_ids)
                clauses.append(f"s.id NOT IN ({placeholders})")
                params.extend(sorted(seen_ids))

            sql = f"""
                SELECT s.id AS slot_id, s.doctor_id, d.name AS doctor_name, d.fee_inr,
                       s.service_type, s.start_iso, s.date_label, s.time_label, s.display_label
                FROM slots s
                JOIN doctors d ON d.id = s.doctor_id
                WHERE {' AND '.join(clauses)}
                ORDER BY s.start_iso ASC
                LIMIT ?
            """
            params.append(take)
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

        if doctor_id or service_type:
            primary = _fetch(doctor_id, service_type, limit)
            for item in primary:
                results.append(item)
                seen_ids.add(item["slot_id"])

        if len(results) < limit:
            fallback = _fetch(None, None, limit - len(results))
            results.extend(fallback)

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

        all_dates = [r["start_iso"] for r in self.conn.execute("SELECT DISTINCT start_iso FROM slots ORDER BY start_iso ASC").fetchall()]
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
            alts = self._nearest_open_slots(doctor_id=resolved_doc_id, limit=max(3, limit))
            return {
                "exact_match": False,
                "slots": alts[:limit],
                "alternatives": alts[:3],
                "message": "No exact open slot for that request; returning nearest open alternatives instead.",
            }

        return {"exact_match": True, "slots": filtered[:limit]}

    def parse_caller_utterance(self, utterance: str) -> dict[str, Any]:
        """Parse multilingual caller query and resolve date/doctor/time against live DB slot dates."""
        all_dates = [
            r["start_iso"]
            for r in self.conn.execute("SELECT DISTINCT start_iso FROM slots ORDER BY start_iso ASC").fetchall()
        ]
        return parse_caller_query(utterance, available_start_isos=all_dates)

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
                (clean_idem, session_token, json.dumps(receipt), now),
            )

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
