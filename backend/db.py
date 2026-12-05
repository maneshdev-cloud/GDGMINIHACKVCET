"""SQLite WAL persistence, atomic locking helpers, and synthetic clinic seed data."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    IST = ZoneInfo("Asia/Kolkata")
except ZoneInfoNotFoundError:
    IST = timezone(timedelta(hours=5, minutes=30), name="IST")


_PIN_PBKDF2_ITERATIONS = 100_000


def hash_pin(pin: str) -> str:
    """Hash a caller PIN using PBKDF2-SHA256 with a random 16-byte salt."""
    clean = str(pin or "")
    if clean.startswith("pbkdf2_sha256$"):
        return clean
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", clean.encode("utf-8"), salt, _PIN_PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${_PIN_PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_pin(stored_pin: str, candidate_pin: str) -> bool:
    """Verify a candidate PIN against a PBKDF2-SHA256 digest (with legacy plaintext fallback)."""
    stored = str(stored_pin or "")
    candidate = str(candidate_pin or "")
    if stored.startswith("pbkdf2_sha256$"):
        parts = stored.split("$", 3)
        if len(parts) != 4:
            return False
        _, iter_s, salt_hex, expected_hex = parts
        try:
            iterations = int(iter_s)
            salt = bytes.fromhex(salt_hex)
        except ValueError:
            return False
        computed = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), salt, iterations).hex()
        return hmac.compare_digest(computed, expected_hex)
    return hmac.compare_digest(stored, candidate)


def now_ist_iso() -> str:
    """Return the current timestamp in Asia/Kolkata ISO-8601 format."""
    return datetime.now(IST).isoformat(timespec="seconds")


def get_db_path() -> str:
    """Resolve the database path/DSN from environment (supports VERIDESK_DB_PATH or DATABASE_URL)."""
    db_url = os.getenv("DATABASE_URL", "").strip()
    if db_url.startswith("sqlite:///"):
        return db_url[len("sqlite:///"):]
    return os.getenv("VERIDESK_DB_PATH", "veridesk.db")


def get_clinic_profile() -> dict[str, Any]:
    """Load optional custom clinic domain config JSON, falling back to default Apex Care synthetic seed."""
    profile_path = os.getenv("CLINIC_PROFILE_PATH", "").strip()
    if profile_path and Path(profile_path).is_file():
        return json.loads(Path(profile_path).read_text(encoding="utf-8"))
    return {
        "name": os.getenv("CLINIC_NAME", "Apex Care Clinic Vasai"),
        "patients": SEED_PATIENTS,
        "doctors": SEED_DOCTORS,
        "kb_facts": SEED_KB_FACTS,
    }


def get_connection(db_path: str | None = None) -> sqlite3.Connection:
    """Open a SQLite connection configured for WAL mode and explicit transactions."""
    resolved = db_path or get_db_path()
    Path(resolved).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        resolved,
        timeout=10.0,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA cache_size=-8000;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    return conn


_CONN_LOCKS_GUARD = threading.Lock()
_CONN_LOCKS: dict[int, threading.RLock] = {}


def _lock_for(conn: sqlite3.Connection) -> threading.RLock:
    cid = id(conn)
    with _CONN_LOCKS_GUARD:
        lock = _CONN_LOCKS.get(cid)
        if lock is None:
            lock = threading.RLock()
            _CONN_LOCKS[cid] = lock
        return lock


@contextmanager
def db_lock(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Serialize read/write statements on a shared check_same_thread=False SQLite connection."""
    with _lock_for(conn):
        yield conn


@contextmanager
def immediate_tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run a per-connection thread-serialized atomic SQLite write transaction using BEGIN IMMEDIATE."""
    with _lock_for(conn):
        conn.execute("BEGIN IMMEDIATE;")
        try:
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS patients (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL UNIQUE,
    pin TEXT NOT NULL,
    dob TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS doctors (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    specialty TEXT NOT NULL,
    default_service TEXT NOT NULL,
    fee_inr INTEGER NOT NULL,
    qualification TEXT NOT NULL DEFAULT '',
    license_number TEXT NOT NULL DEFAULT '',
    license_valid_until TEXT NOT NULL DEFAULT '',
    role_type TEXT NOT NULL DEFAULT 'General Physician (MD)',
    bio_short TEXT NOT NULL DEFAULT '',
    admin_password_hash TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS slots (
    id TEXT PRIMARY KEY,
    doctor_id TEXT NOT NULL REFERENCES doctors(id),
    service_type TEXT NOT NULL,
    start_iso TEXT NOT NULL,
    date_label TEXT NOT NULL,
    time_label TEXT NOT NULL,
    display_label TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('OPEN', 'BOOKED', 'BLOCKED'))
);

CREATE TABLE IF NOT EXISTS appointments (
    id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL REFERENCES patients(id),
    doctor_id TEXT NOT NULL REFERENCES doctors(id),
    slot_id TEXT NOT NULL REFERENCES slots(id),
    service_type TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('BOOKED', 'CANCELLED', 'RESCHEDULED')),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_active_slot_booking
    ON appointments(slot_id)
    WHERE status = 'BOOKED';

CREATE TABLE IF NOT EXISTS idempotency_ops (
    idempotency_key TEXT PRIMARY KEY,
    session_token TEXT NOT NULL,
    operation TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('EXECUTING', 'COMMITTED', 'FAILED')),
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS call_sessions (
    session_token TEXT PRIMARY KEY,
    room_name TEXT NOT NULL,
    caller_label TEXT NOT NULL DEFAULT 'WebRTC Caller',
    verified_patient_id TEXT REFERENCES patients(id),
    verified_at TEXT,
    speech_provider TEXT NOT NULL DEFAULT 'deepgram',
    llm_provider TEXT NOT NULL DEFAULT 'google',
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    resolved INTEGER NOT NULL DEFAULT 0,
    resolution_type TEXT NOT NULL DEFAULT 'UNRESOLVED',
    total_cost_usd REAL NOT NULL DEFAULT 0.0,
    stt_seconds REAL NOT NULL DEFAULT 0.0,
    tts_chars INTEGER NOT NULL DEFAULT 0,
    llm_input_tokens INTEGER NOT NULL DEFAULT 0,
    llm_cached_tokens INTEGER NOT NULL DEFAULT 0,
    llm_output_tokens INTEGER NOT NULL DEFAULT 0,
    p50_latency_ms REAL,
    p95_latency_ms REAL,
    created_at TEXT NOT NULL,
    ended_at TEXT
);

CREATE TABLE IF NOT EXISTS call_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_token TEXT NOT NULL REFERENCES call_sessions(session_token),
    ts_iso TEXT NOT NULL,
    turn_id INTEGER NOT NULL DEFAULT 0,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kb_facts (
    source_id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    version TEXT NOT NULL DEFAULT 'v1'
);

CREATE VIRTUAL TABLE IF NOT EXISTS kb_fts USING fts5(
    source_id UNINDEXED,
    title,
    content
);

CREATE TABLE IF NOT EXISTS handoff_tickets (
    id TEXT PRIMARY KEY,
    session_token TEXT NOT NULL REFERENCES call_sessions(session_token),
    patient_id TEXT,
    patient_verified INTEGER NOT NULL DEFAULT 0,
    intent TEXT NOT NULL,
    reason TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING', 'RESOLVED', 'ACCEPTED', 'CALLBACK_TICKET', 'CLOSED')),
    operator_name TEXT,
    created_at TEXT NOT NULL,
    accepted_at TEXT
);

CREATE TABLE IF NOT EXISTS callback_tickets (
    ticket_id TEXT PRIMARY KEY,
    session_token TEXT NOT NULL,
    patient_id TEXT,
    patient_phone TEXT NOT NULL DEFAULT '',
    patient_name TEXT NOT NULL DEFAULT 'Unverified Caller',
    doctor_id TEXT NOT NULL DEFAULT 'DOC-MEHTA',
    reason TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('PENDING', 'RESOLVED')) DEFAULT 'PENDING',
    source TEXT NOT NULL CHECK(source IN ('WAITLIST', 'LLM_FALLBACK', 'ESCALATION')) DEFAULT 'ESCALATION',
    resolved_by TEXT,
    resolved_at TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_callback_doc_status ON callback_tickets(doctor_id, status, created_at);

CREATE TABLE IF NOT EXISTS config_versions (
    version_id TEXT PRIMARY KEY,
    active INTEGER NOT NULL DEFAULT 0,
    prompt_addendum TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS improvement_proposals (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    cluster_theme TEXT NOT NULL,
    evidence_sessions_json TEXT NOT NULL,
    target_type TEXT NOT NULL CHECK(target_type IN ('kb_fact', 'prompt_policy')),
    target_id TEXT NOT NULL,
    proposed_diff_json TEXT NOT NULL,
    generated_test_json TEXT NOT NULL,
    baseline_score REAL NOT NULL,
    candidate_score REAL NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('DRAFT', 'APPROVED', 'ROLLED_BACK')),
    previous_snapshot_json TEXT NOT NULL,
    reviewed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_slots_status_start ON slots(status, start_iso);
CREATE INDEX IF NOT EXISTS idx_slots_doc_status ON slots(doctor_id, status, start_iso);
CREATE INDEX IF NOT EXISTS idx_appts_patient_status ON appointments(patient_id, status);
CREATE INDEX IF NOT EXISTS idx_events_session_id ON call_events(session_token, id);
"""


SEED_PATIENTS = [
    ("PAT-101", "Aarav Kulkarni", "9820111222", "1234", "1998-05-14"),
    ("PAT-102", "Sneha Patil", "9820333444", "5678", "1995-11-22"),
    ("PAT-103", "Vikram Joshi", "9820555666", "9999", "1992-03-09"),
]

SEED_DOCTORS = [
    ("DOC-MEHTA", "Dr. Ananya Mehta (MD)", "General Physician (MD)", "Consultation", 500),
    ("DOC-SHARMA", "Dr. Rohan Sharma (MD)", "General Physician (MD) & Dental Care", "Dental Cleaning & Consultation", 600),
    ("DOC-NAIR", "Dr. Priya Nair (Specialist)", "Specialist · Diagnostics & Pathology", "Blood Panel & Specialist Consultation", 400),
]

SEED_DOCTOR_METADATA: dict[str, dict[str, str]] = {
    "DOC-MEHTA": {
        "qualification": "MBBS, MD (General Medicine)",
        "license_number": "MMC-2018-44921",
        "license_valid_until": "2029-12-31",
        "role_type": "General Physician (MD)",
        "bio_short": "General consultations, seasonal fever, BP/diabetes management & routine checkups.",
    },
    "DOC-SHARMA": {
        "qualification": "MBBS, MD (Internal Medicine) · BDS",
        "license_number": "MMC-2019-51804",
        "license_valid_until": "2029-12-31",
        "role_type": "General Physician (MD)",
        "bio_short": "General consultations (MD), preventive checkups & dental cleaning procedures.",
    },
    "DOC-NAIR": {
        "qualification": "MBBS, DM (Pathology & Specialist Care)",
        "license_number": "MMC-2016-33109",
        "license_valid_until": "2029-12-31",
        "role_type": "Specialist",
        "bio_short": "Specialist consultations, complex diagnostics & fasting blood panels.",
    },
}

# Salted PBKDF2-SHA256 digests only (zero plaintext credentials in source or SQLite; override via DOCTOR_ADMIN_PASSWORD).
_DEFAULT_DOCTOR_PASS_HASHES: dict[str, str] = {
    "DOC-MEHTA": "pbkdf2_sha256$100000$2b3e82c89f51e30d9f645582ad0c3118$45ce42040fdb580e5c38b3db72c01009d4e2632c83f98a577be071033d6393ef",
    "DOC-SHARMA": "pbkdf2_sha256$100000$a4a43537d2cb223e060d7a1af0ec597c$bd316dc4c9a7ebbf409d7e91d3bd3522892458b6d5d7fe38e4f022d315213af7",
    "DOC-NAIR": "pbkdf2_sha256$100000$be94fa1f3d3a65471fb078c485ee3ef5$d42fbeda0961450c0af8094ed28b57b992c833567ad254da3bc6213d2dd1ee5e",
}


def _resolve_doctor_seed_hash(doc_id: str) -> str:
    env_pw = os.getenv("DOCTOR_ADMIN_PASSWORD", "").strip()
    if env_pw and not env_pw.lower().startswith("your_"):
        return hash_pin(env_pw)
    return _DEFAULT_DOCTOR_PASS_HASHES.get(doc_id) or _DEFAULT_DOCTOR_PASS_HASHES["DOC-MEHTA"]


def normalize_ticket_status(raw_status: str | None) -> str:
    """Normalize primary ticket statuses to PENDING / RESOLVED, mapping legacy statuses cleanly to PENDING."""
    st = str(raw_status or "").strip().upper()
    if st in ("RESOLVED", "CLOSED"):
        return "RESOLVED"
    if st in ("PENDING", "CALLBACK TICKET", "CALLBACK_TICKET", "ACCEPTED", ""):
        return "PENDING"
    return "PENDING"


def _migrate_doctors_schema(conn: sqlite3.Connection) -> None:
    """Idempotently add extended doctor credential columns on pre-existing SQLite databases."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(doctors)").fetchall()}
    migrations = (
        ("qualification", "TEXT NOT NULL DEFAULT ''"),
        ("license_number", "TEXT NOT NULL DEFAULT ''"),
        ("license_valid_until", "TEXT NOT NULL DEFAULT ''"),
        ("role_type", "TEXT NOT NULL DEFAULT 'General Physician (MD)'"),
        ("bio_short", "TEXT NOT NULL DEFAULT ''"),
        ("admin_password_hash", "TEXT NOT NULL DEFAULT ''"),
    )
    with immediate_tx(conn):
        for col_name, col_def in migrations:
            if col_name not in cols:
                conn.execute(f"ALTER TABLE doctors ADD COLUMN {col_name} {col_def};")
        rows = conn.execute("SELECT id, specialty, qualification, license_number, license_valid_until, role_type, bio_short, admin_password_hash FROM doctors").fetchall()
        for row in rows:
            did = row["id"]
            meta = SEED_DOCTOR_METADATA.get(did, {})
            qual = row["qualification"] or meta.get("qualification", "MBBS")
            lic = row["license_number"] or meta.get("license_number", f"MMC-2020-{did[-4:]}")
            lic_exp = row["license_valid_until"] or meta.get("license_valid_until", "2029-12-31")
            role_t = row["role_type"] or meta.get("role_type", "Specialist" if "Specialist" in row["specialty"] else "General Physician (MD)")
            bio = row["bio_short"] or meta.get("bio_short", row["specialty"])
            pw_hash = row["admin_password_hash"] or _resolve_doctor_seed_hash(did)
            conn.execute(
                """
                UPDATE doctors
                SET qualification = ?, license_number = ?, license_valid_until = ?, role_type = ?, bio_short = ?, admin_password_hash = ?
                WHERE id = ?
                """,
                (qual, lic, lic_exp, role_t, bio, pw_hash, did),
            )


def _migrate_tickets_schema(conn: sqlite3.Connection) -> None:
    """Idempotently normalize legacy ticket statuses and allow RESOLVED on handoff_tickets."""
    with immediate_tx(conn):
        ddl_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'handoff_tickets'"
        ).fetchone()
        ddl_sql = str(ddl_row["sql"] or "") if ddl_row else ""
        if ddl_sql and "'RESOLVED'" not in ddl_sql:
            conn.execute(
                """
                CREATE TABLE handoff_tickets__new (
                    id TEXT PRIMARY KEY,
                    session_token TEXT NOT NULL REFERENCES call_sessions(session_token),
                    patient_id TEXT,
                    patient_verified INTEGER NOT NULL DEFAULT 0,
                    intent TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    summary_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING', 'RESOLVED', 'ACCEPTED', 'CALLBACK_TICKET', 'CLOSED')),
                    operator_name TEXT,
                    created_at TEXT NOT NULL,
                    accepted_at TEXT
                );
                """
            )
            conn.execute(
                """
                INSERT INTO handoff_tickets__new (
                    id, session_token, patient_id, patient_verified, intent, reason,
                    summary_json, status, operator_name, created_at, accepted_at
                )
                SELECT id, session_token, patient_id, patient_verified, intent, reason,
                       summary_json,
                       CASE
                           WHEN status IN ('CALLBACK TICKET', 'ACCEPTED') THEN 'PENDING'
                           WHEN status = 'CLOSED' THEN 'RESOLVED'
                           ELSE status
                       END,
                       operator_name, created_at, accepted_at
                FROM handoff_tickets;
                """
            )
            conn.execute("DROP TABLE handoff_tickets;")
            conn.execute("ALTER TABLE handoff_tickets__new RENAME TO handoff_tickets;")

        conn.execute(
            "UPDATE callback_tickets SET status = 'PENDING' WHERE status IN ('CALLBACK TICKET', 'CALLBACK_TICKET', 'ACCEPTED');"
        )
        conn.execute(
            "UPDATE handoff_tickets SET status = 'PENDING' WHERE status IN ('CALLBACK TICKET', 'ACCEPTED');"
        )

SEED_KB_FACTS = [
    (
        "KB-HOURS",
        "hours",
        "Clinic Opening Hours",
        "Apex Care Clinic Vasai is open Monday to Saturday from 9:00 AM to 8:00 PM IST. "
        "We are closed on Sundays, except for pre-booked fasting blood sample collection between 7:00 AM and 9:00 AM.",
    ),
    (
        "KB-LOCATION",
        "location",
        "Clinic Address and Parking",
        "Apex Care Clinic is located at Shop 12, Shanti Residency, Station Road, Vasai West, Maharashtra 401202, "
        "opposite Vasai Road West railway bus stand. Paid two-wheeler and four-wheeler parking is available behind the building.",
    ),
    (
        "KB-SERVICES",
        "services",
        "Available Services and Fees",
        "We offer General Physician (MD) Consultation with Dr. Ananya Mehta (MD) (Rs. 500), General Physician (MD) & Dental Cleaning with Dr. Rohan Sharma (MD) (Rs. 600), "
        "and Specialist & Diagnostic Blood Panel with Dr. Priya Nair (Specialist) (Rs. 400).",
    ),
    (
        "KB-FASTING",
        "prep",
        "Blood Panel Fasting Instructions",
        "For a Fasting Blood Sugar or Lipid Profile Blood Panel, patients must fast for 10 to 12 hours before the slot. "
        "Plain water is allowed, and morning tea, coffee, or milk should be avoided until after the draw.",
    ),
    (
        "KB-RESCHEDULE",
        "policy",
        "Rescheduling and Cancellation Policy",
        "Confirmed appointments can be rescheduled or cancelled free of charge up to 2 hours before the scheduled slot time. "
        "Caller identity verification using registered phone number and 4-digit PIN is required.",
    ),
    (
        "KB-PAYMENT",
        "billing",
        "Payment and Insurance Modes",
        "We accept UPI, debit/credit cards, and cash at the reception desk. Diagnostic bills include GST invoices for reimbursement; "
        "direct cashless TPA insurance is currently not supported.",
    ),
    (
        "KB-REPORTS",
        "diagnostics",
        "Diagnostic Report Turnaround Time",
        "Routine blood panel reports are ready within 6 hours via WhatsApp or email, and printed copies can be collected at reception after 5:00 PM.",
    ),
    (
        "KB-SAFETY",
        "medical_boundary",
        "Emergency and Medical Advice Boundary",
        "The clinic voice desk handles appointments and clinic information only and cannot provide medical diagnosis or prescriptions. "
        "For chest pain, severe bleeding, or medical emergencies, please call 108 or visit the nearest hospital emergency ward immediately.",
    ),
]


def _build_seed_slots(base_date: datetime | None = None) -> list[tuple[str, str, str, str, str, str, str, str]]:
    """Generate deterministic upcoming slots across the next 3 days (including Friday & Saturday labels)."""
    anchor = (base_date or datetime.now(IST)).replace(hour=0, minute=0, second=0, microsecond=0)
    # Build 3 days of slots starting tomorrow so demo dates are always fresh and upcoming.
    days = [anchor + timedelta(days=offset) for offset in (1, 2, 3)]
    time_specs = [
        ("1000", 10, 0, "10:00 AM"),
        ("1100", 11, 0, "11:00 AM"),
        ("1400", 14, 0, "2:00 PM"),
        ("1630", 16, 30, "4:30 PM"),
    ]
    rows: list[tuple[str, str, str, str, str, str, str, str]] = []
    for day_idx, day in enumerate(days):
        day_code = day.strftime("%Y%m%d")
        date_label = day.strftime("%A, %b %d")
        for doc_id, _, _, service_type, _ in SEED_DOCTORS:
            doc_short = doc_id.split("-")[1][:3]
            for t_code, hour, minute, time_label in time_specs:
                slot_dt = day.replace(hour=hour, minute=minute)
                slot_id = f"SLT-{doc_short}-{day_code}-{t_code}"
                # Reserve 2 specific slots for seeded existing appointments.
                is_prebooked = (
                    (day_idx == 0 and doc_id == "DOC-MEHTA" and t_code == "1000")
                    or (day_idx == 1 and doc_id == "DOC-SHARMA" and t_code == "1400")
                )
                status = "BOOKED" if is_prebooked else "OPEN"
                display_label = f"{date_label} at {time_label} ({doc_id})"
                rows.append(
                    (
                        slot_id,
                        doc_id,
                        service_type,
                        slot_dt.isoformat(timespec="seconds"),
                        date_label,
                        time_label,
                        display_label,
                        status,
                    )
                )
    return rows


def _seed_initial_data(conn: sqlite3.Connection) -> None:
    """Insert synthetic clinic patients, doctors, slots, KB entries, and sample tickets."""
    profile = get_clinic_profile()
    patients = [
        (p[0], p[1], p[2], hash_pin(p[3]), p[4])
        for p in profile.get("patients", SEED_PATIENTS)
    ]
    raw_doctors = profile.get("doctors", SEED_DOCTORS)
    doctors = []
    for d in raw_doctors:
        did, dname, dspec, dsvc, dfee = d[:5]
        meta = SEED_DOCTOR_METADATA.get(did, {})
        doctors.append(
            (
                did,
                dname,
                dspec,
                dsvc,
                dfee,
                meta.get("qualification", "MBBS"),
                meta.get("license_number", f"MMC-2020-{did[-4:]}"),
                meta.get("license_valid_until", "2029-12-31"),
                meta.get("role_type", "Specialist" if "Specialist" in dspec else "General Physician (MD)"),
                meta.get("bio_short", dspec),
                _resolve_doctor_seed_hash(did),
            )
        )
    kb_facts = [tuple(f) for f in profile.get("kb_facts", SEED_KB_FACTS)]
    with immediate_tx(conn):
        conn.executemany(
            "INSERT INTO patients (id, name, phone, pin, dob) VALUES (?, ?, ?, ?, ?)",
            patients,
        )
        conn.executemany(
            """
            INSERT INTO doctors (
                id, name, specialty, default_service, fee_inr,
                qualification, license_number, license_valid_until, role_type, bio_short, admin_password_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            doctors,
        )
        slots = _build_seed_slots()
        conn.executemany(
            """
            INSERT INTO slots (id, doctor_id, service_type, start_iso, date_label, time_label, display_label, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            slots,
        )
        now = now_ist_iso()
        prebooked_mehta = next(s[0] for s in slots if s[1] == "DOC-MEHTA" and s[7] == "BOOKED")
        prebooked_sharma = next(s[0] for s in slots if s[1] == "DOC-SHARMA" and s[7] == "BOOKED")
        conn.executemany(
            """
            INSERT INTO appointments (id, patient_id, doctor_id, slot_id, service_type, status, notes, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'BOOKED', ?, ?, ?)
            """,
            [
                ("APT-1001", "PAT-101", "DOC-MEHTA", prebooked_mehta, "Consultation", "Initial routine checkup", now, now),
                ("APT-1002", "PAT-102", "DOC-SHARMA", prebooked_sharma, "Dental Cleaning", "Annual cleaning", now, now),
            ],
        )
        for source_id, category, title, content in kb_facts:
            conn.execute(
                "INSERT INTO kb_facts (source_id, category, title, content, active, version) VALUES (?, ?, ?, ?, 1, 'v1')",
                (source_id, category, title, content),
            )
            conn.execute(
                "INSERT INTO kb_fts (source_id, title, content) VALUES (?, ?, ?)",
                (source_id, title, content),
            )
        conn.execute(
            "INSERT INTO config_versions (version_id, active, prompt_addendum, note, created_at) VALUES ('v1', 1, '', 'Initial clinic desk policy v1', ?)",
            (now,),
        )
        conn.executemany(
            """
            INSERT INTO callback_tickets (
                ticket_id, session_token, patient_id, patient_phone, patient_name,
                doctor_id, reason, status, source, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    "TCK-CB101",
                    "seed-session-mehta",
                    "PAT-101",
                    "9820111222",
                    "Aarav Kulkarni",
                    "DOC-MEHTA",
                    "Follow-up prescription query after morning consultation",
                    "PENDING",
                    "ESCALATION",
                    now,
                ),
                (
                    "TCK-CB102",
                    "seed-session-nair",
                    "PAT-103",
                    "9820555666",
                    "Vikram Joshi",
                    "DOC-NAIR",
                    "Requested priority specialist diagnostic panel slot",
                    "PENDING",
                    "WAITLIST",
                    now,
                ),
            ],
        )


def reset_db_in_place(conn: sqlite3.Connection) -> None:
    """Reset all clinic tables and re-seed demo data atomically on the open WAL connection."""
    with immediate_tx(conn):
        for table in (
            "call_events",
            "handoff_tickets",
            "callback_tickets",
            "idempotency_ops",
            "appointments",
            "slots",
            "kb_facts",
            "kb_fts",
            "config_versions",
            "improvement_proposals",
            "call_sessions",
            "patients",
            "doctors",
        ):
            conn.execute(f"DELETE FROM {table};")
    _seed_initial_data(conn)


def init_db(db_path: str | None = None, reset: bool = False) -> sqlite3.Connection:
    """Initialize schema and seed synthetic clinic data if empty (or when reset=True)."""
    resolved = db_path or get_db_path()
    if reset and resolved != ":memory:":
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{resolved}{suffix}")
            if p.exists():
                p.unlink()

    conn = get_connection(resolved)
    conn.executescript(SCHEMA_SQL)
    _migrate_doctors_schema(conn)
    _migrate_tickets_schema(conn)

    existing_patients = conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0]
    if existing_patients == 0:
        _seed_initial_data(conn)
    else:
        legacy_rows = conn.execute(
            "SELECT id, pin FROM patients WHERE pin NOT LIKE 'pbkdf2_sha256$%'"
        ).fetchall()
        if legacy_rows:
            with immediate_tx(conn):
                for row in legacy_rows:
                    conn.execute(
                        "UPDATE patients SET pin = ? WHERE id = ?",
                        (hash_pin(row["pin"]), row["id"]),
                    )

    return conn


def rebuild_kb_fts(conn: sqlite3.Connection) -> None:
    """Synchronize the SQLite FTS5 index from active kb_facts rows."""
    conn.execute("DELETE FROM kb_fts;")
    rows = conn.execute("SELECT source_id, title, content FROM kb_facts WHERE active = 1").fetchall()
    conn.executemany(
        "INSERT INTO kb_fts (source_id, title, content) VALUES (?, ?, ?)",
        [(r["source_id"], r["title"], r["content"]) for r in rows],
    )


def seed_demo_session(conn: sqlite3.Connection, session_token: str, room_name: str) -> None:
    """Create a call session row if missing."""
    with _lock_for(conn):
        conn.execute(
            """
            INSERT OR IGNORE INTO call_sessions (session_token, room_name, created_at)
            VALUES (?, ?, ?)
            """,
            (session_token, room_name, now_ist_iso()),
        )


def log_call_event(
    conn: sqlite3.Connection,
    session_token: str,
    event_type: str,
    payload: dict,
    turn_id: int = 0,
) -> None:
    """Persist a structured call/tool/latency/verification telemetry event."""
    with _lock_for(conn):
        seed_demo_session(conn, session_token, "auto-session")
        conn.execute(
            """
            INSERT INTO call_events (session_token, ts_iso, turn_id, event_type, payload_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (session_token, now_ist_iso(), turn_id, event_type, json.dumps(payload)),
        )
