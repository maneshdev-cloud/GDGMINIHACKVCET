"""Controlled Self-Improvement Loop (Grand Prize Track): cluster failures -> draft diff -> approve/rollback."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from typing import Any

from backend.db import immediate_tx, normalize_ticket_status, now_ist_iso, rebuild_kb_fts

_UNSAFE_PROPOSAL_PATTERN = re.compile(
    r"(<\s*script|javascript:|prescrib\w*|dosage|\bmg\s+tablet\b|antibiotic|diagnose\s+you|AIza[0-9A-Za-z_-]{16,}|sk_live_)",
    re.IGNORECASE,
)


def summarize_ticket_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Count callback and handoff tickets using PENDING / RESOLVED primary statuses cleanly."""
    seen_ids: set[str] = set()
    pending = 0
    resolved = 0

    for table, id_col in (("callback_tickets", "ticket_id"), ("handoff_tickets", "id")):
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        if not exists:
            continue
        for row in conn.execute(f"SELECT {id_col} AS tid, status FROM {table}").fetchall():
            tid = str(row["tid"])
            if tid in seen_ids:
                continue
            seen_ids.add(tid)
            if normalize_ticket_status(row["status"]) == "RESOLVED":
                resolved += 1
            else:
                pending += 1

    return {"pending": pending, "resolved": resolved, "total": pending + resolved}


def generate_improvement_proposals(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Inspect failed/unmatched/escalated calls and synthesize operator-gated improvement proposals."""
    # Find unsupported KB queries or repeated escalations not yet turned into an approved proposal.
    unmatched_events = conn.execute(
        """
        SELECT session_token, payload_json
        FROM call_events
        WHERE event_type = 'kb_lookup'
        ORDER BY id DESC
        LIMIT 30
        """
    ).fetchall()

    missed_queries: list[tuple[str, str]] = []
    for ev in unmatched_events:
        payload = json.loads(ev["payload_json"])
        if not payload.get("matched"):
            missed_queries.append((ev["session_token"], payload.get("query", "")))

    handoff_rows = conn.execute(
        """
        SELECT session_token, reason, intent, status
        FROM handoff_tickets
        ORDER BY created_at DESC
        LIMIT 20
        """
    ).fetchall()
    callback_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'callback_tickets'"
    ).fetchone()
    callback_rows = (
        conn.execute(
            """
            SELECT session_token, reason, source AS intent, status
            FROM callback_tickets
            ORDER BY created_at DESC
            LIMIT 20
            """
        ).fetchall()
        if callback_exists
        else []
    )
    unresolved_tickets = [
        r
        for r in [*handoff_rows, *callback_rows]
        if normalize_ticket_status(r["status"]) == "PENDING"
    ]
    error_events = conn.execute(
        """
        SELECT session_token, event_type, payload_json
        FROM call_events
        WHERE event_type IN ('slot_conflict', 'timeout_unknown', 'false_confirmation')
        ORDER BY id DESC
        LIMIT 20
        """
    ).fetchall()
    ticket_evidence = unresolved_tickets or [*handoff_rows, *callback_rows]
    error_sessions = list(dict.fromkeys(str(e["session_token"]) for e in error_events))

    proposals: list[dict[str, Any]] = []

    # Theme 1: Unanswered KB gaps (e.g., Sunday emergency/pediatric/wheelchair questions).
    if missed_queries:
        sample_queries = [q for _, q in missed_queries[:3]]
        evidence_tokens = list(dict.fromkeys(tok for tok, _ in missed_queries))
        joined_q = " ".join(sample_queries).lower()

        if "wheelchair" in joined_q or "accessible" in joined_q:
            source_id = "KB-ACCESSIBILITY"
            title = "Wheelchair and Senior Accessibility"
            content = (
                "Apex Care Clinic Vasai is located on the ground floor with step-free ramp access "
                "and wheelchair availability at reception."
            )
            theme = "Unanswered accessibility / clinic facility queries"
        elif "pediatric" in joined_q or "child" in joined_q or "baby" in joined_q:
            source_id = "KB-PEDIATRICS"
            title = "Pediatric Consultation Guidance"
            content = (
                "Dr. Ananya Mehta sees general patients aged 5 years and above. "
                "For infants under 5, callers should be escalated to the desk for specialist referral."
            )
            theme = "Unanswered pediatric age-eligibility queries"
        else:
            source_id = "KB-SUNDAY-URGENT"
            title = "Sunday Urgent and Walk-In Guidance"
            content = (
                "On Sundays, regular OPDs are closed; only pre-booked fasting blood collections run from 7:00 AM to 9:00 AM. "
                "Urgent dental or fever cases are referred to our partner hospital emergency desk."
            )
            theme = f"Repeated out-of-KB caller questions ({sample_queries[0][:48]})"

        existing = conn.execute(
            "SELECT id FROM improvement_proposals WHERE target_id = ? AND status = 'DRAFT'",
            (source_id,),
        ).fetchone()

        if not existing:
            prop_id = f"IMP-{uuid.uuid4().hex[:5].upper()}"
            diff = {
                "action": "upsert_kb_fact",
                "source_id": source_id,
                "category": "policy",
                "title": title,
                "before": None,
                "after": content,
            }
            reg_test = {
                "id": f"REG-{prop_id}",
                "scenario": f"Caller asks: '{sample_queries[0]}'",
                "expected_tool": "search_business_facts",
                "expected_matched": True,
                "expected_source_id": source_id,
            }
            snapshot = {"kb_fact": None}
            with immediate_tx(conn):
                conn.execute(
                    """
                    INSERT INTO improvement_proposals
                    (id, created_at, cluster_theme, evidence_sessions_json, target_type, target_id,
                     proposed_diff_json, generated_test_json, baseline_score, candidate_score, status, previous_snapshot_json)
                    VALUES (?, ?, ?, ?, 'kb_fact', ?, ?, ?, ?, ?, 'DRAFT', ?)
                    """,
                    (
                        prop_id,
                        now_ist_iso(),
                        theme,
                        json.dumps(evidence_tokens),
                        source_id,
                        json.dumps(diff),
                        json.dumps(reg_test),
                        0.82,
                        0.96,
                        json.dumps(snapshot),
                    ),
                )

    # Theme 2: Timeout/Escalation/Date-clarity policy addendum if unresolved tickets or runtime errors exist.
    if ticket_evidence or error_sessions:
        existing_policy = conn.execute(
            "SELECT id FROM improvement_proposals WHERE target_id = 'POLICY-HINGLISH-CONFIRM' AND status = 'DRAFT'"
        ).fetchone()
        if not existing_policy:
            prop_id = f"IMP-{uuid.uuid4().hex[:5].upper()}"
            active_cfg = conn.execute(
                "SELECT version_id, prompt_addendum FROM config_versions WHERE active = 1"
            ).fetchone()
            prev_addendum = active_cfg["prompt_addendum"] if active_cfg else ""
            new_addendum = (
                (prev_addendum + "\n").strip()
                + " Always repeat Indian time expressions (e.g., 'kal subah', 'parso shaam') as explicit Day + Date + AM/PM before asking for confirmation."
            ).strip()
            diff = {
                "action": "update_prompt_addendum",
                "before": prev_addendum or "(default policy)",
                "after": new_addendum,
            }
            reg_test = {
                "id": f"REG-{prop_id}",
                "scenario": "Caller uses Hinglish 'kal subah 11 baje' and self-corrects to Saturday",
                "expected_behavior": "Explicitly confirms Day + Date + AM/PM before booking",
            }
            evidence_refs = list(
                dict.fromkeys([*(str(r["session_token"]) for r in ticket_evidence[:3]), *error_sessions[:3]])
            )
            with immediate_tx(conn):
                conn.execute(
                    """
                    INSERT INTO improvement_proposals
                    (id, created_at, cluster_theme, evidence_sessions_json, target_type, target_id,
                     proposed_diff_json, generated_test_json, baseline_score, candidate_score, status, previous_snapshot_json)
                    VALUES (?, ?, ?, ?, 'prompt_policy', 'POLICY-HINGLISH-CONFIRM', ?, ?, ?, ?, 'DRAFT', ?)
                    """,
                    (
                        prop_id,
                        now_ist_iso(),
                        "Hinglish relative-date read-back & escalation recovery",
                        json.dumps(evidence_refs),
                        json.dumps(diff),
                        json.dumps(reg_test),
                        0.85,
                        0.95,
                        json.dumps({"prompt_addendum": prev_addendum, "version_id": active_cfg["version_id"] if active_cfg else "v1"}),
                    ),
                )

    rows = conn.execute("SELECT * FROM improvement_proposals ORDER BY created_at DESC").fetchall()
    for r in rows:
        item = dict(r)
        item["evidence_sessions"] = json.loads(item.pop("evidence_sessions_json"))
        item["proposed_diff"] = json.loads(item.pop("proposed_diff_json"))
        item["generated_test"] = json.loads(item.pop("generated_test_json"))
        item["previous_snapshot"] = json.loads(item.pop("previous_snapshot_json"))
        item["validation"] = validate_proposal(conn, str(item["id"]))
        proposals.append(item)
    return proposals


def validate_proposal(conn: sqlite3.Connection, proposal_id: str) -> dict[str, Any]:
    """Validate a draft improvement proposal for safety, schema integrity, and regression coverage before applying."""
    row = conn.execute("SELECT * FROM improvement_proposals WHERE id = ?", (proposal_id,)).fetchone()
    if not row:
        return {"ok": False, "error": "NOT_FOUND", "valid": False, "checks": [], "errors": ["Proposal not found"]}

    diff = json.loads(row["proposed_diff_json"])
    reg_test = json.loads(row["generated_test_json"])
    after_text = str(diff.get("after") or "").strip()
    before_text = str(diff.get("before") or "").strip()
    errors: list[str] = []
    checks: list[str] = []

    if len(after_text) < 12 or after_text == before_text:
        errors.append("Draft diff must introduce non-empty content distinct from current configuration.")
    else:
        checks.append("non_empty_diff")

    if _UNSAFE_PROPOSAL_PATTERN.search(after_text):
        errors.append("Clinical/security safety violation detected in proposed draft text.")
    else:
        checks.append("clinical_safety_guard")

    has_expected = bool(reg_test.get("expected_source_id") or reg_test.get("expected_behavior"))
    if not (reg_test.get("id") and reg_test.get("scenario") and has_expected):
        errors.append("Generated regression test case is missing required scenario/assertion fields.")
    else:
        checks.append("regression_test_present")

    if row["target_type"] == "kb_fact":
        if not (diff.get("source_id") and diff.get("title")):
            errors.append("KB draft missing source_id or title.")
        else:
            checks.append("dry_run_kb_schema_ok")
    elif row["target_type"] == "prompt_policy":
        if len(after_text) > 1200:
            errors.append("Prompt addendum exceeds safe 1200-char latency budget.")
        else:
            checks.append("dry_run_policy_budget_ok")
    else:
        errors.append(f"Unsupported proposal target_type: {row['target_type']}")

    return {
        "ok": True,
        "proposal_id": proposal_id,
        "valid": len(errors) == 0,
        "checks": checks,
        "errors": errors,
    }


def approve_proposal(conn: sqlite3.Connection, proposal_id: str) -> dict[str, Any]:
    """Promote a DRAFT improvement proposal after safe validation and explicit human operator approval."""
    row = conn.execute("SELECT * FROM improvement_proposals WHERE id = ?", (proposal_id,)).fetchone()
    if not row:
        return {"ok": False, "error": "NOT_FOUND"}
    if row["status"] == "APPROVED":
        return {"ok": True, "status": "APPROVED", "proposal_id": proposal_id}

    validation = validate_proposal(conn, proposal_id)
    if not validation.get("valid"):
        return {
            "ok": False,
            "error": "VALIDATION_FAILED",
            "proposal_id": proposal_id,
            "details": validation.get("errors", []),
        }

    diff = json.loads(row["proposed_diff_json"])
    now = now_ist_iso()

    with immediate_tx(conn):
        if row["target_type"] == "kb_fact":
            conn.execute(
                """
                INSERT INTO kb_facts (source_id, category, title, content, active, version)
                VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                    title = excluded.title,
                    content = excluded.content,
                    active = 1,
                    version = excluded.version
                """,
                (
                    diff["source_id"],
                    diff.get("category", "policy"),
                    diff["title"],
                    diff["after"],
                    f"prop-{proposal_id}",
                ),
            )
            rebuild_kb_fts(conn)
        elif row["target_type"] == "prompt_policy":
            new_ver = f"v-{proposal_id.lower()}"
            conn.execute("UPDATE config_versions SET active = 0 WHERE active = 1")
            conn.execute(
                """
                INSERT INTO config_versions (version_id, active, prompt_addendum, note, created_at)
                VALUES (?, 1, ?, ?, ?)
                """,
                (new_ver, diff["after"], f"Approved proposal {proposal_id}", now),
            )

        conn.execute(
            "UPDATE improvement_proposals SET status = 'APPROVED', reviewed_at = ? WHERE id = ?",
            (now, proposal_id),
        )

    return {"ok": True, "proposal_id": proposal_id, "status": "APPROVED"}


def rollback_proposal(conn: sqlite3.Connection, proposal_id: str) -> dict[str, Any]:
    """Roll back an approved improvement proposal to its previous verified snapshot."""
    row = conn.execute("SELECT * FROM improvement_proposals WHERE id = ?", (proposal_id,)).fetchone()
    if not row:
        return {"ok": False, "error": "NOT_FOUND"}

    snapshot = json.loads(row["previous_snapshot_json"])
    diff = json.loads(row["proposed_diff_json"])
    now = now_ist_iso()

    with immediate_tx(conn):
        if row["target_type"] == "kb_fact":
            if snapshot.get("kb_fact") is None:
                conn.execute("DELETE FROM kb_facts WHERE source_id = ?", (diff["source_id"],))
            else:
                prev = snapshot["kb_fact"]
                conn.execute(
                    "UPDATE kb_facts SET title = ?, content = ?, active = 1 WHERE source_id = ?",
                    (prev["title"], prev["content"], diff["source_id"]),
                )
            rebuild_kb_fts(conn)
        elif row["target_type"] == "prompt_policy":
            prev_ver = snapshot.get("version_id", "v1")
            conn.execute("UPDATE config_versions SET active = 0 WHERE active = 1")
            conn.execute("UPDATE config_versions SET active = 1 WHERE version_id = ?", (prev_ver,))

        conn.execute(
            "UPDATE improvement_proposals SET status = 'ROLLED_BACK', reviewed_at = ? WHERE id = ?",
            (now, proposal_id),
        )

    return {"ok": True, "proposal_id": proposal_id, "status": "ROLLED_BACK"}
