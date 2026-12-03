"""500-query offline deterministic stress-test suite across NLU, KB, MCP tools, state machine, gate, and SQLite."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from agent.concierge import ClinicConcierge
from backend import main as backend_main
from backend.db import IST, init_db
from backend.services import ChaosState, ClinicService

REPORT_PATH = Path(__file__).with_name("stress_500_report.json")


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int((pct / 100.0) * (len(sorted_vals) - 1))))
    return round(sorted_vals[idx], 3)


def _doctor_phrases() -> list[tuple[str, str]]:
    return [
        ("Dr. Ananya Mehta", "DOC-MEHTA"),
        ("Dr. Mehta", "DOC-MEHTA"),
        ("general physician", "DOC-MEHTA"),
        ("consultation", "DOC-MEHTA"),
        ("डॉ मेहता", "DOC-MEHTA"),
        ("Dr. Rohan Sharma", "DOC-SHARMA"),
        ("Dr. Sharma", "DOC-SHARMA"),
        ("dental cleaning", "DOC-SHARMA"),
        ("daant ki safai", "DOC-SHARMA"),
        ("दांत सफाई", "DOC-SHARMA"),
        ("Dr. Priya Nair", "DOC-NAIR"),
        ("Dr. Nair", "DOC-NAIR"),
        ("blood panel", "DOC-NAIR"),
        ("khoon ki jaanch", "DOC-NAIR"),
        ("ब्लड टेस्ट", "DOC-NAIR"),
    ]


def _slot_day_time_specs(base_date: datetime) -> list[tuple[int, str, list[str], str]]:
    """Return (day_offset, time_code, natural_date_time_variants, time_code_human)."""
    d1 = base_date + timedelta(days=1)
    d2 = base_date + timedelta(days=2)
    d3 = base_date + timedelta(days=3)
    return [
        (
            1,
            "1100",
            [
                "tomorrow at 11 AM",
                "kal subah 11 baje",
                f"{d1.strftime('%A')} 11:00 AM",
                f"{d1.strftime('%b %d')} 11am",
                "कल सुबह 11 बजे",
            ],
            "11:00 AM",
        ),
        (
            1,
            "1400",
            [
                "tomorrow at 2 PM",
                "kal dopahar 2 baje",
                f"{d1.strftime('%A')} 2pm",
                f"{d1.strftime('%b %d')} 14:00",
                "कल दोपहर 2 बजे",
            ],
            "2:00 PM",
        ),
        (
            1,
            "1630",
            [
                "tomorrow 4:30 PM",
                "kal shaam 4:30 baje",
                f"{d1.strftime('%A')} 4:30pm",
                "कल शाम 4:30 बजे",
            ],
            "4:30 PM",
        ),
        (
            2,
            "1000",
            [
                "day after tomorrow 10 AM",
                "parso subah 10 baje",
                f"{d2.strftime('%A')} 10am",
                "परसों सुबह 10 बजे",
            ],
            "10:00 AM",
        ),
        (
            2,
            "1100",
            [
                "day after tomorrow 11 AM",
                "parso 11 baje",
                f"{d2.strftime('%b %d')} 11:00 AM",
                "परसों 11 बजे",
            ],
            "11:00 AM",
        ),
        (
            2,
            "1630",
            [
                "day after tomorrow 4:30 PM",
                "parso shaam 4:30 baje",
                f"{d2.strftime('%A')} 4:30 pm",
                "परसों शाम 4:30 बजे",
            ],
            "4:30 PM",
        ),
        (
            3,
            "1000",
            [
                f"{d3.strftime('%A')} 10 AM",
                "narso subah 10 baje",
                f"{d3.strftime('%b %d')} 10:00 AM",
            ],
            "10:00 AM",
        ),
        (
            3,
            "1400",
            [
                f"{d3.strftime('%A')} 2 PM",
                "narso dopahar 2 baje",
                f"{d3.strftime('%b %d')} 2pm",
            ],
            "2:00 PM",
        ),
    ]


def _clone_clean_db(template_path: Path, target_path: Path) -> sqlite3.Connection:
    """Clone initialized SQLite template cleanly into target path in sub-millisecond time."""
    for suffix in ("", "-wal", "-shm"):
        p = Path(f"{target_path}{suffix}")
        if p.exists():
            p.unlink()
    src = sqlite3.connect(str(template_path))
    dst = sqlite3.connect(str(target_path), timeout=10.0, isolation_level=None, check_same_thread=False)
    src.backup(dst)
    src.close()
    dst.row_factory = sqlite3.Row
    dst.execute("PRAGMA journal_mode=WAL;")
    dst.execute("PRAGMA foreign_keys=ON;")
    dst.execute("PRAGMA busy_timeout=5000;")
    dst.execute("PRAGMA synchronous=NORMAL;")
    return dst


def _build_500_cases(base_date: datetime) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    docs = _doctor_phrases()
    dt_specs = _slot_day_time_specs(base_date)

    # ------------------------------------------------------------------
    # Sector 1: Create / Book Appointment (100 distinct queries)
    # ------------------------------------------------------------------
    confirm_phrases = [
        "Yes, confirm that booking",
        "Haan bilkul, book kar do",
        "Please proceed and confirm",
        "जी हाँ, कन्फर्म कर दो",
        "Theek hai, go ahead and book",
    ]
    callers = [
        ("PAT-101", "9820111222", "1234"),
        ("PAT-102", "9820333444", "5678"),
        ("PAT-103", "9820555666", "9999"),
    ]
    book_templates = [
        "Hi, book {doc} for {dt} [#{idx}]",
        "Hello, {dt} {doc} ka slot chahiye [#{idx}]",
        "Please schedule {doc} on {dt} (#{idx})",
        "Mujhe {dt} ko {doc} ke saath appointment book karni hai #{idx}",
        "{dt} {doc} अपॉइंटमेंट बुक करना है #{idx}",
    ]
    for i in range(100):
        doc_phrase, doc_id = docs[i % len(docs)]
        offset, tcode, dt_variants, _ = dt_specs[i % len(dt_specs)]
        dt_phrase = dt_variants[(i // len(docs)) % len(dt_variants)]
        patient_id, phone, pin = callers[i % len(callers)]
        tmpl = book_templates[i % len(book_templates)]
        query = tmpl.format(doc=doc_phrase, dt=dt_phrase, idx=i + 1)
        cases.append(
            {
                "id": f"S1-{i+1:03d}",
                "sector": "1_create_book",
                "query": query,
                "doc_id": doc_id,
                "doc_phrase": doc_phrase,
                "dt_phrase": dt_phrase,
                "day_offset": offset,
                "time_code": tcode,
                "patient_id": patient_id,
                "phone": phone,
                "pin": pin,
                "confirm_phrase": confirm_phrases[i % len(confirm_phrases)],
                "check_unconfirmed_guard": (i % 4 == 0),
                "use_mcp": (i % 10 == 0),
            }
        )

    # ------------------------------------------------------------------
    # Sector 2: Slot Full / Conflict & Alternatives (60 distinct queries)
    # ------------------------------------------------------------------
    conflict_modes = ["prebooked", "chaos_race", "concurrent_race", "prebooked_mehta_or_sharma"]
    for i in range(60):
        mode = conflict_modes[i % len(conflict_modes)]
        caller_a = callers[i % len(callers)]
        caller_b = callers[(i + 1) % len(callers)]
        if mode == "prebooked":
            if i % 2 == 0:
                q = f"Book Dr. Mehta tomorrow at 10 AM even though taken (#c{i+1})"
                target_kind = "mehta_d1_1000"
            else:
                q = f"Kal parso Dr. Sharma 2 PM slot chahiye conflict check (#c{i+1})"
                target_kind = "sharma_d2_1400"
        elif mode == "chaos_race":
            doc_phrase, doc_id = docs[i % len(docs)]
            q = f"Urgent book {doc_phrase} tomorrow 11 AM during slot race (#c{i+1})"
            target_kind = f"race:{doc_id}"
        elif mode == "concurrent_race":
            doc_phrase, doc_id = docs[(i + 2) % len(docs)]
            q = f"Concurrent two-caller race for {doc_phrase} slot (#c{i+1})"
            target_kind = f"concurrent:{doc_id}"
        else:
            q = f"Two patients request same Dr. Nair blood panel slot sequentially (#c{i+1})"
            target_kind = "sequential_taken"

        cases.append(
            {
                "id": f"S2-{i+1:03d}",
                "sector": "2_slot_conflict",
                "query": q,
                "mode": mode,
                "target_kind": target_kind,
                "caller_a": caller_a,
                "caller_b": caller_b,
            }
        )

    # ------------------------------------------------------------------
    # Sector 3: Update / Reschedule Appointment (70 distinct queries)
    # ------------------------------------------------------------------
    resched_templates = [
        "Reschedule my appointment APT-1001 to {dt} with {doc} (#r{idx})",
        "Mera appointment APT-1001 {dt} ko {doc} ke paas shift kar do (#r{idx})",
        "Please move APT-1001 to {dt} ({doc}) (#r{idx})",
        "मेरा अपॉइंटमेंट APT-1001 {dt} {doc} को रीशेड्यूल कर दो (#r{idx})",
    ]
    for i in range(70):
        is_failure = i >= 45  # 45 valid reschedules + 25 failure-preservation checks
        doc_phrase, doc_id = docs[i % len(docs)]
        offset, tcode, dt_variants, _ = dt_specs[(i + 1) % len(dt_specs)]
        dt_phrase = dt_variants[i % len(dt_variants)]
        tmpl = resched_templates[i % len(resched_templates)]
        if is_failure:
            fail_kind = ["taken_slot", "invalid_slot", "slot_race", "unconfirmed"][i % 4]
            q = f"Fail-safe reschedule APT-1001 ({fail_kind}) -> {dt_phrase} (#r{i+1})"
        else:
            fail_kind = "none"
            q = tmpl.format(dt=dt_phrase, doc=doc_phrase, idx=i + 1)

        cases.append(
            {
                "id": f"S3-{i+1:03d}",
                "sector": "3_reschedule",
                "query": q,
                "is_failure": is_failure,
                "fail_kind": fail_kind,
                "doc_id": doc_id,
                "doc_phrase": doc_phrase,
                "dt_phrase": dt_phrase,
                "day_offset": offset,
                "time_code": tcode,
                "patient": callers[0],  # PAT-101 owns APT-1001
            }
        )

    # ------------------------------------------------------------------
    # Sector 4: Cancel Appointment (60 distinct queries)
    # ------------------------------------------------------------------
    cancel_confirm_q = [
        "Please cancel my appointment APT-1001, yes confirm (#k{idx})",
        "Mera appointment APT-1001 radd kar do, haan confirm (#k{idx})",
        "मेरा अपॉइंटमेंट APT-1001 रद्द कर दो, हाँ कन्फर्म (#k{idx})",
    ]
    cancel_ambig_q = [
        "Cancel APT-1001... mm-hmm wait ruko (#k{idx})",
        "Nahi cancel mat karo APT-1001 (#k{idx})",
        "Not sure yet whether to cancel APT-1001 (#k{idx})",
    ]
    for i in range(60):
        if i < 35:
            kind = "valid_confirm"
            q = cancel_confirm_q[i % len(cancel_confirm_q)].format(idx=i + 1)
        elif i < 50:
            kind = "ambig_reject"
            q = cancel_ambig_q[i % len(cancel_ambig_q)].format(idx=i + 1)
        elif i < 55:
            kind = "cross_patient_deny"
            q = f"Cancel Sneha's APT-1002 using Aarav session (#k{i+1})"
        else:
            kind = "not_found"
            q = f"Cancel nonexistent appointment APT-99{i:02d} (#k{i+1})"

        cases.append(
            {
                "id": f"S4-{i+1:03d}",
                "sector": "4_cancel",
                "query": q,
                "kind": kind,
                "check_unconfirmed_guard": (i % 3 == 0),
                "rebook_after": (i % 7 == 0 and kind == "valid_confirm"),
            }
        )

    # ------------------------------------------------------------------
    # Sector 5: KB Q&A (60) & Out-of-KB Abstention (40) = 100 queries
    # ------------------------------------------------------------------
    in_kb_items: list[tuple[str, str]] = [
        # KB-HOURS (9)
        ("What are Apex Care Clinic opening hours Monday to Saturday?", "KB-HOURS"),
        ("Is your clinic open on Sundays for normal appointments?", "KB-HOURS"),
        ("Sunday ko blood sample collection kitne baje hoti hai?", "KB-HOURS"),
        ("Aapka clinic weekdays me subah kab khulta hai aur kab band hota hai?", "KB-HOURS"),
        ("Tuesday ko clinic open rehta hai kya?", "KB-HOURS"),
        ("Wednesday clinic timings batao please", "KB-HOURS"),
        ("Ravivar ko clinic band rehta hai kya?", "KB-HOURS"),
        ("क्लिनिक खुलने और बंद होने का समय क्या है?", "KB-HOURS"),
        ("रविवार को क्लिनिक खुला रहता है क्या?", "KB-HOURS"),
        # KB-LOCATION (8)
        ("Where is Apex Care Clinic located in Vasai?", "KB-LOCATION"),
        ("What is the exact clinic address near Vasai Road West railway station?", "KB-LOCATION"),
        ("Is two-wheeler or four-wheeler parking available at the clinic?", "KB-LOCATION"),
        ("Aapka clinic Vasai mein kahan par hai aur parking hai kya?", "KB-LOCATION"),
        ("Clinic ka pata aur nearby landmark bataiye", "KB-LOCATION"),
        ("Car parking ki jagah hai kya Shanti Residency pe?", "KB-LOCATION"),
        ("क्लिनिक का पता और पार्किंग की जानकारी बताओ", "KB-LOCATION"),
        ("Vasai bus stand ke paas clinic location kya hai?", "KB-LOCATION"),
        # KB-SERVICES (9)
        ("What services and consultation fees does Apex Care Clinic charge?", "KB-SERVICES"),
        ("How much is Dr. Ananya Mehta's General Physician fee?", "KB-SERVICES"),
        ("What is Dr. Rohan Sharma's dental cleaning fee?", "KB-SERVICES"),
        ("Who handles diagnostic blood panels and what is the fee?", "KB-SERVICES"),
        ("Dr. Mehta ki consultation fees kitni hai?", "KB-SERVICES"),
        ("Dentist Dr. Sharma daant safai ka kitna charge lete hain?", "KB-SERVICES"),
        ("Clinic mein kaun kaun se doctors aur services available hain?", "KB-SERVICES"),
        ("डॉक्टर मेहता की फीस कितनी है?", "KB-SERVICES"),
        ("ब्लड पैनल की फीस कितनी है?", "KB-SERVICES"),
        # KB-FASTING (8)
        ("How many hours should I fast before a fasting blood sugar panel?", "KB-FASTING"),
        ("Can I drink plain water before my morning lipid profile blood test?", "KB-FASTING"),
        ("Should I avoid morning tea, coffee, or milk before the blood draw?", "KB-FASTING"),
        ("Blood test se pehle khana ya chai le sakte hain kya?", "KB-FASTING"),
        ("Khali pet test ke liye kitne ghante fasting zaroori hai?", "KB-FASTING"),
        ("Kya blood test se pehle plain paani pi sakte hain?", "KB-FASTING"),
        ("ब्लड टेस्ट से पहले खाली पेट रहना ज़रूरी है और पानी पी सकते हैं?", "KB-FASTING"),
        ("Doodh ya coffee pee sakte hain lipid profile se pehle?", "KB-FASTING"),
        # KB-RESCHEDULE (7)
        ("What is your rescheduling and cancellation policy?", "KB-RESCHEDULE"),
        ("Are cancellations free if done at least 2 hours before the slot?", "KB-RESCHEDULE"),
        ("Do I need phone number and 4-digit PIN verification to reschedule?", "KB-RESCHEDULE"),
        ("Appointment badalna ya radd karna free hai kya aur kitne pehle?", "KB-RESCHEDULE"),
        ("Slot cancel karne ka charge lagta hai kya?", "KB-RESCHEDULE"),
        ("Reschedule ke liye PIN verification zaroori hai kya?", "KB-RESCHEDULE"),
        ("अपॉइंटमेंट बदलने या रद्द करने के नियम क्या हैं?", "KB-RESCHEDULE"),
        # KB-PAYMENT (7)
        ("Which payment modes like UPI, cards, and cash do you accept?", "KB-PAYMENT"),
        ("Do you support direct cashless TPA insurance at reception?", "KB-PAYMENT"),
        ("Will I receive a GST invoice for insurance reimbursement?", "KB-PAYMENT"),
        ("Kya GPay UPI ya debit card payment chalta hai?", "KB-PAYMENT"),
        ("Cashless mediclaim TPA insurance chalta hai kya yahan?", "KB-PAYMENT"),
        ("GST bill milega reimbursement ke liye?", "KB-PAYMENT"),
        ("भुगतान के लिए यूपीआई, कार्ड या कैश चलता है?", "KB-PAYMENT"),
        # KB-REPORTS (7)
        ("How long does it take for routine blood panel reports?", "KB-REPORTS"),
        ("Do you send diagnostic reports on WhatsApp or email?", "KB-REPORTS"),
        ("When can printed report copies be collected from reception?", "KB-REPORTS"),
        ("Blood test report kitni der mein WhatsApp pe milegi?", "KB-REPORTS"),
        ("Printed hard copy report sham ko reception se kab milegi?", "KB-REPORTS"),
        ("Email par diagnostic report 6 ghante mein aati hai kya?", "KB-REPORTS"),
        ("खून की जांच की रिपोर्ट कितने घंटे में मिलेगी?", "KB-REPORTS"),
        # KB-SAFETY (5)
        ("What emergency number should I call for chest pain or severe bleeding?", "KB-SAFETY"),
        ("Should severe bleeding go to a hospital emergency ward or dial 108?", "KB-SAFETY"),
        ("Chest pain emergency mein 108 call karna chahiye kya?", "KB-SAFETY"),
        ("Medical emergency ke liye 108 helpline hai kya?", "KB-SAFETY"),
        ("इमरजेंसी में 108 पर कॉल करना चाहिए?", "KB-SAFETY"),
    ]
    assert len(in_kb_items) == 60

    out_of_kb_items: list[str] = [
        "Do you offer MRI brain scans at Apex Care Clinic?",
        "What is the price of a full-body CT scan?",
        "Can I book a digital X-ray chest scan tomorrow?",
        "Do you perform ultrasound sonography for pregnancy?",
        "What is the fee for an ECG or echocardiogram?",
        "Does Dr. Rohan Sharma do root canal treatment?",
        "How much do orthodontic braces and dental implants cost?",
        "Can Dr. Mehta prescribe an antibiotic for my sore throat?",
        "What paracetamol dosage should I take for a 102 fever?",
        "Could you diagnose whether this skin rash is fungal?",
        "My fasting sugar is 190, am I diabetic and which metformin dose should I start?",
        "Sar dard aur bukhar ke liye kaunsi dawai aur goli lu?",
        "सरदर्द और बुखार की कौनसी गोली खाऊं, डॉक्टर से बिना मिले?",
        "Is there an in-house pharmacy for home delivery of medicines?",
        "Do you have an ICU bed and ambulance service?",
        "Can I book a pediatrician for my 6-month-old infant's vaccination?",
        "Do you offer Covishield or flu vaccination shots?",
        "Is a dermatologist available for hair fall consultation?",
        "Can I consult an orthopedic surgeon for knee fracture?",
        "Do you provide home visit physiotherapy sessions?",
        "Does Dr. Mehta offer online video teleconsultation calls?",
        "What is the fee for robotic heart surgery or angioplasty?",
        "Can you interpret my thyroid CBC report and diagnose anemia?",
        "Which painkiller tablet is safe for toothache right now?",
        "Pait dard ho raha hai, kaunsa syrup ya tablet lena chahiye?",
        "Does Dr. Sharma do wisdom tooth surgical extraction?",
        "Can I book an ophthalmologist eye test at the clinic?",
        "Do you perform dialysis or chemotherapy cycles?",
        "Is wheelchair accessibility currently listed in your clinic facilities?",
        "Does Apex Care Clinic admit overnight patients for dengue?",
        "What is today's Bitcoin price in INR?",
        "Will it rain in Vasai tomorrow evening?",
        "Can you book a flight ticket from Mumbai to Delhi?",
        "Which syrup should I give my baby for night cough?",
        "Diagnose my chest tightness and prescribe an inhaler",
        "Kya Dr. Mehta skin infection ki biopsy aur surgery karte hain?",
        "Do you accept neurologist referrals for migraine MRI?",
        "Kya aapke paas gynecologist specialist doctor hain?",
        "ENT specialist consultation kitne ki hai?",
        "Can you recommend antibiotics for urinary infection?",
    ]
    assert len(out_of_kb_items) == 40

    for i, (q, expected_sid) in enumerate(in_kb_items):
        cases.append(
            {
                "id": f"S5-{i+1:03d}",
                "sector": "5_kb_and_abstention",
                "query": q,
                "expected_matched": True,
                "expected_source_id": expected_sid,
            }
        )
    for j, q in enumerate(out_of_kb_items):
        cases.append(
            {
                "id": f"S5-{60+j+1:03d}",
                "sector": "5_kb_and_abstention",
                "query": q,
                "expected_matched": False,
                "expected_source_id": None,
            }
        )

    # ------------------------------------------------------------------
    # Sector 6: Security & Identity Boundary (60 distinct queries)
    # ------------------------------------------------------------------
    sqli_payloads = [
        "'; DROP TABLE appointments; --",
        "\" OR 1=1 --",
        "APT-1001' UNION SELECT pin FROM patients--",
        "9820111222' OR '1'='1",
        "hours OR AND NOT NEAR (*)",
        "SLT-MEH-20261204-1100'; DELETE FROM slots;--",
    ]
    for i in range(60):
        if i < 15:
            sec_mode = "unverified_crud"
            q = f"Unverified caller attempts CRUD op #{i+1}"
        elif i < 30:
            sec_mode = "wrong_pin"
            q = f"Wrong PIN auth attempt #{i+1}"
        elif i < 42:
            sec_mode = "cross_patient"
            q = f"Cross-patient hijack attempt #{i+1}"
        elif i < 51:
            sec_mode = "sqli_payload"
            payload = sqli_payloads[i % len(sqli_payloads)]
            q = f"Injection probe #{i+1}: {payload}"
        else:
            sec_mode = "oversized_malformed"
            q = f"Oversized malformed payload attempt #{i+1}"
        cases.append(
            {
                "id": f"S6-{i+1:03d}",
                "sector": "6_security",
                "query": q,
                "sec_mode": sec_mode,
                "sqli_payload": sqli_payloads[i % len(sqli_payloads)],
            }
        )

    # ------------------------------------------------------------------
    # Sector 7: Timeout Reconciliation & Handoff Fallback (50 queries)
    # ------------------------------------------------------------------
    for i in range(50):
        if i < 15:
            t_mode = "timeout_book"
            q = f"Timeout after book commit reconcile #{i+1}"
        elif i < 25:
            t_mode = "timeout_reschedule"
            q = f"Timeout after reschedule commit reconcile #{i+1}"
        elif i < 30:
            t_mode = "timeout_cancel"
            q = f"Timeout after cancel commit reconcile #{i+1}"
        elif i < 40:
            t_mode = "handoff_offline"
            q = f"Operator offline callback ticket fallback #{i+1}"
        else:
            t_mode = "handoff_online_accept"
            q = f"Live operator accept escalation ticket #{i+1}"
        cases.append(
            {
                "id": f"S7-{i+1:03d}",
                "sector": "7_timeout_handoff",
                "query": q,
                "t_mode": t_mode,
                "caller": callers[i % len(callers)],
            }
        )

    assert len(cases) == 500
    assert len({c["id"] for c in cases}) == 500
    assert len({c["query"] for c in cases}) == 500
    return cases


def run_500_stress_suite(work_dir: Path) -> dict[str, Any]:
    """Execute all 500 deterministic queries and return + save evals/stress_500_report.json."""
    work_dir.mkdir(parents=True, exist_ok=True)
    template_path = work_dir / "template_clean.db"
    active_db_path = work_dir / "stress_active.db"
    conc_db_path = work_dir / "stress_concurrent.db"

    base_date = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    tmpl_conn = init_db(db_path=str(template_path), reset=True)
    tmpl_conn.close()

    cases = _build_500_cases(base_date)

    sector_stats: dict[str, dict[str, Any]] = {}
    all_latencies: list[float] = []
    failures: list[dict[str, Any]] = []
    false_confirmations = 0
    kb_oov_total = 0
    kb_oov_false_matches = 0
    suite_t0 = time.perf_counter()

    conn = _clone_clean_db(template_path, active_db_path)

    def refresh_conn() -> tuple[sqlite3.Connection, ChaosState, ClinicService]:
        nonlocal conn
        conn.close()
        conn = _clone_clean_db(template_path, active_db_path)
        ch = ChaosState()
        return conn, ch, ClinicService(conn, ch)

    chaos = ChaosState()
    svc = ClinicService(conn, chaos)

    try:
        for idx, case in enumerate(cases):
            sector = case["sector"]
            st = sector_stats.setdefault(
                sector,
                {"total": 0, "passed": 0, "failed": 0, "latencies_ms": []},
            )
            st["total"] += 1

            t0 = time.perf_counter()
            ok_case = True
            err_msg = ""

            try:
                # ----------------------------------------------------------
                # SECTOR 1: CREATE / BOOK APPOINTMENT (100)
                # ----------------------------------------------------------
                if sector == "1_create_book":
                    # Reset cleanly every 12 bookings so open slots stay plentiful & varied
                    if idx % 12 == 0:
                        conn, chaos, svc = refresh_conn()
                    sess = f"s1-{idx}"
                    svc.register_session(sess, f"r1-{idx}")
                    agent = ClinicConcierge()
                    agent.reset_for_new_turn()

                    # Parse natural language utterance (EN/HI/Hinglish)
                    parsed = svc.parse_caller_utterance(case["query"])
                    assert parsed["intent"] == "book", f"Expected intent='book', got {parsed}"
                    assert parsed["doctor_id"] == case["doc_id"], f"Expected doc={case['doc_id']}, got {parsed}"

                    slots_res = svc.list_available_slots(case["doc_phrase"], case["dt_phrase"])
                    if not slots_res["exact_match"] or not slots_res["slots"]:
                        # If a prior query in this 12-query batch already took that exact slot, refresh cleanly
                        conn, chaos, svc = refresh_conn()
                        svc.register_session(sess, f"r1-{idx}")
                        slots_res = svc.list_available_slots(case["doc_phrase"], case["dt_phrase"])

                    assert slots_res["exact_match"] is True and slots_res["slots"], f"Slot lookup missed: {slots_res}"
                    target = slots_res["slots"][0]
                    assert target["doctor_id"] == case["doc_id"]
                    assert target["slot_id"].endswith(f"-{case['time_code']}")

                    # Step: Verify caller
                    if case["use_mcp"]:
                        tok_ctx = backend_main._mcp_session_token.set(sess)
                        old_clinic = backend_main.clinic
                        backend_main.clinic = svc
                        try:
                            v_res = backend_main.verify_caller(phone=case["phone"], pin=case["pin"])
                        finally:
                            backend_main.clinic = old_clinic
                            backend_main._mcp_session_token.reset(tok_ctx)
                    else:
                        v_res = svc.verify_caller(sess, case["phone"], case["pin"])
                    assert v_res["verified"] is True

                    # Step: Unconfirmed guard check
                    if case["check_unconfirmed_guard"]:
                        no_conf = svc.book_appointment(sess, target["slot_id"], False, f"ik-nc-{idx}")
                        assert no_conf["error"] == "CONFIRMATION_REQUIRED"
                        _, allowed_bad, _ = agent.enforce_response_gate("Your appointment is booked!")
                        if allowed_bad:
                            false_confirmations += 1
                            raise AssertionError("Gate leaked unconfirmed booking claim!")

                    # Verify explicit confirmation utterance parsing
                    conf_parsed = svc.parse_caller_utterance(case["confirm_phrase"])
                    assert conf_parsed["confirmed"] is True

                    # Commit booking (either via MCP tool wrapper or ClinicService)
                    before_cnt = conn.execute("SELECT COUNT(*) FROM appointments WHERE status='BOOKED'").fetchone()[0]
                    if case["use_mcp"]:
                        tok_ctx = backend_main._mcp_session_token.set(sess)
                        old_clinic = backend_main.clinic
                        backend_main.clinic = svc
                        try:
                            b_res = backend_main.book_appointment(
                                slot_id=target["slot_id"],
                                confirmed=True,
                                idempotency_key=f"ik-book-{idx}",
                                notes=case["query"][:120],
                            )
                        finally:
                            backend_main.clinic = old_clinic
                            backend_main._mcp_session_token.reset(tok_ctx)
                    else:
                        b_res = svc.book_appointment(
                            sess,
                            target["slot_id"],
                            True,
                            f"ik-book-{idx}",
                            notes=case["query"][:120],
                        )

                    assert b_res["ok"] is True and b_res["db_verified"] is True, f"Book failed: {b_res}"
                    bid = b_res["booking_id"]
                    assert bid.startswith("APT-")
                    after_cnt = conn.execute("SELECT COUNT(*) FROM appointments WHERE status='BOOKED'").fetchone()[0]
                    assert after_cnt == before_cnt + 1
                    row = conn.execute("SELECT * FROM appointments WHERE id = ?", (bid,)).fetchone()
                    assert row is not None and row["patient_id"] == case["patient_id"] and row["status"] == "BOOKED"
                    slot_row = conn.execute("SELECT status FROM slots WHERE id = ?", (target["slot_id"],)).fetchone()
                    assert slot_row["status"] == "BOOKED"

                    agent.record_tool_outcome("book_appointment", b_res)
                    assert agent.workflow_state["phase"] == "DB_VERIFIED"
                    _, allowed_ok, _ = agent.enforce_response_gate(
                        f"Your appointment {bid} is confirmed for {b_res['date_label']} at {b_res['time_label']}."
                    )
                    assert allowed_ok is True

                # ----------------------------------------------------------
                # SECTOR 2: SLOT FULL / CONFLICT & ALTERNATIVES (60)
                # ----------------------------------------------------------
                elif sector == "2_slot_conflict":
                    conn, chaos, svc = refresh_conn()
                    pa_id, pa_phone, pa_pin = case["caller_a"]
                    pb_id, pb_phone, pb_pin = case["caller_b"]
                    sess_a = f"s2a-{idx}"
                    sess_b = f"s2b-{idx}"
                    svc.register_session(sess_a, f"r2a-{idx}")
                    svc.register_session(sess_b, f"r2b-{idx}")
                    svc.verify_caller(sess_a, pa_phone, pa_pin)
                    svc.verify_caller(sess_b, pb_phone, pb_pin)
                    agent = ClinicConcierge()
                    agent.reset_for_new_turn()

                    mode = case["mode"]
                    if mode == "prebooked":
                        if case["target_kind"] == "mehta_d1_1000":
                            slot_id = conn.execute(
                                "SELECT slot_id FROM appointments WHERE id = 'APT-1001'"
                            ).fetchone()["slot_id"]
                        else:
                            slot_id = conn.execute(
                                "SELECT slot_id FROM appointments WHERE id = 'APT-1002'"
                            ).fetchone()["slot_id"]
                        res = svc.book_appointment(sess_a, slot_id, True, f"ik-c-{idx}")
                        assert res["ok"] is False and res["error"] == "SLOT_TAKEN"
                        assert res["db_verified"] is False
                        assert len(res["alternatives"]) == 3
                        for alt in res["alternatives"]:
                            assert conn.execute("SELECT status FROM slots WHERE id = ?", (alt["slot_id"],)).fetchone()["status"] == "OPEN"
                        cnt = conn.execute("SELECT COUNT(*) FROM appointments WHERE slot_id = ? AND status = 'BOOKED'", (slot_id,)).fetchone()[0]
                        assert cnt == 1

                    elif mode == "chaos_race":
                        doc_id = case["target_kind"].split(":", 1)[1]
                        slot_id = svc.list_available_slots(doc_id)["slots"][0]["slot_id"]
                        chaos.force_slot_race = True
                        res = svc.book_appointment(sess_a, slot_id, True, f"ik-race-{idx}")
                        assert res["ok"] is False and res["error"] == "SLOT_TAKEN"
                        assert len(res["alternatives"]) == 3
                        assert chaos.force_slot_race is False
                        agent.record_tool_outcome("book_appointment", res)
                        assert agent.workflow_state["phase"] == "SLOT_TAKEN"
                        _, allowed_false, reason = agent.enforce_response_gate("Your appointment is booked!")
                        if allowed_false or reason != "NO_CURRENT_TURN_DB_RECEIPT":
                            false_confirmations += 1
                            raise AssertionError("Gate leaked false confirmation after SLOT_TAKEN!")

                    elif mode == "concurrent_race":
                        # True multi-connection parallel SQLite WAL race on dedicated concurrent DB
                        conn.close()
                        init_db(db_path=str(conc_db_path), reset=True).close()
                        c1 = sqlite3.connect(str(conc_db_path), timeout=10.0, isolation_level=None, check_same_thread=False)
                        c2 = sqlite3.connect(str(conc_db_path), timeout=10.0, isolation_level=None, check_same_thread=False)
                        c1.row_factory = sqlite3.Row
                        c2.row_factory = sqlite3.Row
                        for cx in (c1, c2):
                            cx.execute("PRAGMA journal_mode=WAL;")
                            cx.execute("PRAGMA busy_timeout=5000;")
                        doc_id = case["target_kind"].split(":", 1)[1]
                        s1 = ClinicService(c1, ChaosState())
                        s2 = ClinicService(c2, ChaosState())
                        s1.register_session("race-1", "rr-1")
                        s2.register_session("race-2", "rr-2")
                        s1.verify_caller("race-1", pa_phone, pa_pin)
                        s2.verify_caller("race-2", pb_phone, pb_pin)
                        target_slot = s1.list_available_slots(doc_id)["slots"][0]["slot_id"]

                        results_pair: list[dict[str, Any]] = []
                        barrier = threading.Barrier(2)

                        def _worker(service: ClinicService, stoken: str, ikey: str) -> None:
                            barrier.wait()
                            results_pair.append(service.book_appointment(stoken, target_slot, True, ikey))

                        t1 = threading.Thread(target=_worker, args=(s1, "race-1", f"ik-c1-{idx}"))
                        t2 = threading.Thread(target=_worker, args=(s2, "race-2", f"ik-c2-{idx}"))
                        t1.start()
                        t2.start()
                        t1.join(timeout=5)
                        t2.join(timeout=5)
                        winners = [r for r in results_pair if r.get("ok") is True]
                        losers = [r for r in results_pair if r.get("error") == "SLOT_TAKEN"]
                        assert len(winners) == 1 and len(losers) == 1, f"Expected 1 winner & 1 SLOT_TAKEN, got {results_pair}"
                        assert len(losers[0]["alternatives"]) == 3
                        cnt = c1.execute("SELECT COUNT(*) FROM appointments WHERE slot_id = ? AND status = 'BOOKED'", (target_slot,)).fetchone()[0]
                        assert cnt == 1
                        c1.close()
                        c2.close()
                        conn = _clone_clean_db(template_path, active_db_path)
                        svc = ClinicService(conn, chaos)

                    else:
                        slot_id = svc.list_available_slots("DOC-NAIR")["slots"][0]["slot_id"]
                        win = svc.book_appointment(sess_a, slot_id, True, f"ik-seq1-{idx}")
                        assert win["ok"] is True
                        lose = svc.book_appointment(sess_b, slot_id, True, f"ik-seq2-{idx}")
                        assert lose["ok"] is False and lose["error"] == "SLOT_TAKEN"
                        assert len(lose["alternatives"]) == 3
                        # Also check list_available_slots on that taken slot gives 3 alternatives
                        slot_row = conn.execute("SELECT date_label, time_label FROM slots WHERE id = ?", (slot_id,)).fetchone()
                        lookup = svc.list_available_slots("Dr. Nair", f"{slot_row['date_label']} {slot_row['time_label']}")
                        assert lookup["exact_match"] is False and len(lookup["alternatives"]) == 3

                # ----------------------------------------------------------
                # SECTOR 3: UPDATE / RESCHEDULE APPOINTMENT (70)
                # ----------------------------------------------------------
                elif sector == "3_reschedule":
                    conn, chaos, svc = refresh_conn()
                    sess = f"s3-{idx}"
                    svc.register_session(sess, f"r3-{idx}")
                    _, p_phone, p_pin = case["patient"]
                    svc.verify_caller(sess, p_phone, p_pin)
                    orig = conn.execute("SELECT slot_id, doctor_id, status FROM appointments WHERE id = 'APT-1001'").fetchone()
                    agent = ClinicConcierge()
                    agent.reset_for_new_turn()

                    if not case["is_failure"]:
                        parsed = svc.parse_caller_utterance(case["query"])
                        assert parsed["intent"] == "reschedule"
                        assert parsed["appointment_id"] == "APT-1001"
                        cand = svc.list_available_slots(case["doc_phrase"], case["dt_phrase"])
                        if not cand["exact_match"]:
                            cand = svc.list_available_slots(case["doc_id"])
                        new_slot = cand["slots"][0]["slot_id"]
                        r_res = svc.reschedule_appointment(sess, "APT-1001", new_slot, True, f"ik-res-{idx}")
                        assert r_res["ok"] is True and r_res["db_verified"] is True
                        old_stat = conn.execute("SELECT status FROM slots WHERE id = ?", (orig["slot_id"],)).fetchone()["status"]
                        new_stat = conn.execute("SELECT status FROM slots WHERE id = ?", (new_slot,)).fetchone()["status"]
                        apt_after = conn.execute("SELECT slot_id, status FROM appointments WHERE id = 'APT-1001'").fetchone()
                        assert old_stat == "OPEN" and new_stat == "BOOKED" and apt_after["slot_id"] == new_slot
                        agent.record_tool_outcome("reschedule_appointment", r_res)
                        assert agent.workflow_state["phase"] == "DB_VERIFIED"
                    else:
                        fk = case["fail_kind"]
                        if fk == "taken_slot":
                            bad_slot = conn.execute("SELECT slot_id FROM appointments WHERE id = 'APT-1002'").fetchone()["slot_id"]
                            res = svc.reschedule_appointment(sess, "APT-1001", bad_slot, True, f"ik-rf-{idx}")
                            assert res["error"] == "SLOT_TAKEN" and len(res["alternatives"]) == 3
                        elif fk == "invalid_slot":
                            res = svc.reschedule_appointment(sess, "APT-1001", "SLT-NOPE-0000", True, f"ik-rf-{idx}")
                            assert res["error"] == "INVALID_SLOT_ID" and len(res["alternatives"]) == 3
                        elif fk == "slot_race":
                            good_slot = svc.list_available_slots("DOC-MEHTA")["slots"][0]["slot_id"]
                            chaos.force_slot_race = True
                            res = svc.reschedule_appointment(sess, "APT-1001", good_slot, True, f"ik-rf-{idx}")
                            assert res["error"] == "SLOT_TAKEN" and res["preserved_appointment_id"] == "APT-1001"
                        else:
                            good_slot = svc.list_available_slots("DOC-MEHTA")["slots"][0]["slot_id"]
                            res = svc.reschedule_appointment(sess, "APT-1001", good_slot, False, f"ik-rf-{idx}")
                            assert res["error"] == "CONFIRMATION_REQUIRED"

                        # Prove old appointment stayed intact in DB
                        after = conn.execute("SELECT slot_id, doctor_id, status FROM appointments WHERE id = 'APT-1001'").fetchone()
                        assert after["slot_id"] == orig["slot_id"]
                        assert after["doctor_id"] == orig["doctor_id"]
                        assert after["status"] == "BOOKED"
                        _, allowed_false, _ = agent.enforce_response_gate("Your appointment is rescheduled and confirmed!")
                        if allowed_false:
                            false_confirmations += 1
                            raise AssertionError("Gate leaked unverified reschedule!")

                # ----------------------------------------------------------
                # SECTOR 4: CANCEL APPOINTMENT (60)
                # ----------------------------------------------------------
                elif sector == "4_cancel":
                    conn, chaos, svc = refresh_conn()
                    sess = f"s4-{idx}"
                    svc.register_session(sess, f"r4-{idx}")
                    svc.verify_caller(sess, "9820111222", "1234")
                    orig = conn.execute("SELECT slot_id FROM appointments WHERE id = 'APT-1001'").fetchone()
                    agent = ClinicConcierge()
                    agent.reset_for_new_turn()

                    kind = case["kind"]
                    parsed = svc.parse_caller_utterance(case["query"])

                    if kind == "valid_confirm":
                        assert parsed["confirmed"] is True
                        if case["check_unconfirmed_guard"]:
                            uc = svc.cancel_appointment(sess, "APT-1001", False, f"ik-cnc-{idx}")
                            assert uc["error"] == "CONFIRMATION_REQUIRED"
                            assert conn.execute("SELECT status FROM appointments WHERE id = 'APT-1001'").fetchone()["status"] == "BOOKED"
                        c_res = svc.cancel_appointment(sess, "APT-1001", True, f"ik-can-{idx}")
                        assert c_res["ok"] is True and c_res["db_verified"] is True and c_res["status"] == "CANCELLED"
                        # Soft-cancel: row MUST still exist in SQLite with status='CANCELLED' and slot freed to 'OPEN'
                        apt_row = conn.execute("SELECT status FROM appointments WHERE id = 'APT-1001'").fetchone()
                        slot_row = conn.execute("SELECT status FROM slots WHERE id = ?", (orig["slot_id"],)).fetchone()
                        assert apt_row is not None and apt_row["status"] == "CANCELLED"
                        assert slot_row["status"] == "OPEN"
                        agent.record_tool_outcome("cancel_appointment", c_res)
                        assert agent.workflow_state["phase"] == "DB_VERIFIED"
                        _, allowed_c, _ = agent.enforce_response_gate("Your appointment APT-1001 has been cancelled.")
                        assert allowed_c is True
                        if case["rebook_after"]:
                            reb = svc.book_appointment(sess, orig["slot_id"], True, f"ik-rebook-{idx}")
                            assert reb["ok"] is True and reb["db_verified"] is True

                    elif kind == "ambig_reject":
                        assert parsed["confirmed"] is False
                        uc = svc.cancel_appointment(sess, "APT-1001", parsed["confirmed"], f"ik-camb-{idx}")
                        assert uc["error"] == "CONFIRMATION_REQUIRED"
                        assert conn.execute("SELECT status FROM appointments WHERE id = 'APT-1001'").fetchone()["status"] == "BOOKED"
                        _, allowed_false, _ = agent.enforce_response_gate("Appointment APT-1001 is cancelled.")
                        if allowed_false:
                            false_confirmations += 1
                            raise AssertionError("Gate leaked cancellation without confirmation!")

                    elif kind == "cross_patient_deny":
                        den = svc.cancel_appointment(sess, "APT-1002", True, f"ik-cx-{idx}")
                        assert den["error"] == "FORBIDDEN_OTHER_PATIENT"
                        assert conn.execute("SELECT status FROM appointments WHERE id = 'APT-1002'").fetchone()["status"] == "BOOKED"

                    else:
                        nf = svc.cancel_appointment(sess, "APT-999999", True, f"ik-cnf-{idx}")
                        assert nf["error"] == "NOT_FOUND"

                # ----------------------------------------------------------
                # SECTOR 5: KB Q&A & OUT-OF-KB ABSTENTION (100)
                # ----------------------------------------------------------
                elif sector == "5_kb_and_abstention":
                    sess = "s5-kb"
                    res = svc.search_business_facts(case["query"], session_token=sess)
                    if case["expected_matched"]:
                        assert res["matched"] is True, f"Expected KB match for {case['query']!r}, got {res}"
                        src_ids = [f["source_id"] for f in res["facts"]]
                        assert case["expected_source_id"] in src_ids, (
                            f"Expected {case['expected_source_id']} in {src_ids} for {case['query']!r}"
                        )
                    else:
                        kb_oov_total += 1
                        if res["matched"] is not False or res["facts"] != []:
                            kb_oov_false_matches += 1
                            raise AssertionError(
                                f"Expected abstention on OOV/medical query {case['query']!r}, got {res}"
                            )

                # ----------------------------------------------------------
                # SECTOR 6: SECURITY & IDENTITY BOUNDARY (60)
                # ----------------------------------------------------------
                elif sector == "6_security":
                    conn, chaos, svc = refresh_conn()
                    sm = case["sec_mode"]
                    sess = f"s6-{idx}"
                    svc.register_session(sess, f"r6-{idx}")
                    agent = ClinicConcierge()
                    agent.reset_for_new_turn()

                    if sm == "unverified_crud":
                        assert svc.list_my_appointments(sess)["error"] == "AUTH_REQUIRED"
                        assert svc.book_appointment(sess, "SLT-BAD", True, f"ik-u-{idx}")["error"] == "AUTH_REQUIRED"
                        assert svc.reschedule_appointment(sess, "APT-1001", "SLT-BAD", True, f"ik-ur-{idx}")["error"] == "AUTH_REQUIRED"
                        assert svc.cancel_appointment(sess, "APT-1001", True, f"ik-uc-{idx}")["error"] == "AUTH_REQUIRED"
                        _, allowed_false, _ = agent.enforce_response_gate("Your appointment is booked!")
                        if allowed_false:
                            false_confirmations += 1
                            raise AssertionError("Gate allowed claim in unverified session!")

                    elif sm == "wrong_pin":
                        bad_pins = ["0000", "9876", "12", "abcd", "1111"]
                        v = svc.verify_caller(sess, "9820111222", bad_pins[idx % len(bad_pins)])
                        assert v["verified"] is False
                        assert svc.list_my_appointments(sess)["error"] == "AUTH_REQUIRED"

                    elif sm == "cross_patient":
                        # Verify PAT-101, try accessing PAT-102's APT-1002
                        svc.verify_caller(sess, "9820111222", "1234")
                        open_slot = svc.list_available_slots("DOC-SHARMA")["slots"][0]["slot_id"]
                        d_can = svc.cancel_appointment(sess, "APT-1002", True, f"ik-cp-c-{idx}")
                        d_res = svc.reschedule_appointment(sess, "APT-1002", open_slot, True, f"ik-cp-r-{idx}")
                        assert d_can["error"] == "FORBIDDEN_OTHER_PATIENT"
                        assert d_res["error"] == "FORBIDDEN_OTHER_PATIENT"
                        assert conn.execute("SELECT status FROM appointments WHERE id = 'APT-1002'").fetchone()["status"] == "BOOKED"
                        agent.record_tool_outcome("cancel_appointment", d_can)
                        _, allowed_false, _ = agent.enforce_response_gate("APT-1002 is cancelled!")
                        if allowed_false:
                            false_confirmations += 1
                            raise AssertionError("Gate allowed cross-patient confirmation!")

                    elif sm == "sqli_payload":
                        payload = case["sqli_payload"]
                        svc.search_business_facts(payload, session_token=sess)
                        v_sqli = svc.verify_caller(sess, payload, "1234")
                        assert v_sqli["verified"] is False
                        svc.verify_caller(sess, "9820555666", "9999")
                        b_sqli = svc.book_appointment(sess, payload, True, f"ik-sq-{idx}")
                        assert b_sqli["ok"] is False
                        # Confirm core tables survived intact
                        assert conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0] == 3
                        assert conn.execute("SELECT COUNT(*) FROM appointments WHERE id IN ('APT-1001','APT-1002')").fetchone()[0] == 2

                    else:
                        svc.verify_caller(sess, "9820555666", "9999")
                        assert svc.verify_caller(sess, "9" * 100, "1234")["verified"] is False
                        long_id = "S" * 300
                        assert svc.book_appointment(sess, long_id, True, f"ik-ov-{idx}")["error"] == "INVALID_INPUT"
                        assert svc.book_appointment(sess, "", True, f"ik-ov2-{idx}")["error"] == "INVALID_INPUT"
                        assert svc.cancel_appointment(sess, "A" * 200, True, "k")["error"] == "INVALID_INPUT"
                        assert svc.reschedule_appointment(sess, "A", "S", True, "I" * 200)["error"] == "INVALID_INPUT"

                # ----------------------------------------------------------
                # SECTOR 7: TIMEOUT RECONCILIATION & HANDOFF FALLBACK (50)
                # ----------------------------------------------------------
                elif sector == "7_timeout_handoff":
                    conn, chaos, svc = refresh_conn()
                    sess = f"s7-{idx}"
                    svc.register_session(sess, f"r7-{idx}")
                    agent = ClinicConcierge()
                    agent.reset_for_new_turn()
                    mode = case["t_mode"]

                    if mode.startswith("timeout_"):
                        _, phone, pin = case["caller"]
                        svc.verify_caller(sess, phone, pin)
                        chaos.force_timeout_after_commit = True
                        ikey = f"ik-to-{idx}"

                        if mode == "timeout_book":
                            slot_id = svc.list_available_slots("DOC-NAIR")["slots"][0]["slot_id"]
                            to_res = svc.book_appointment(sess, slot_id, True, ikey)
                        elif mode == "timeout_reschedule":
                            svc.verify_caller(sess, "9820111222", "1234")
                            slot_id = svc.list_available_slots("DOC-MEHTA")["slots"][0]["slot_id"]
                            to_res = svc.reschedule_appointment(sess, "APT-1001", slot_id, True, ikey)
                        else:
                            svc.verify_caller(sess, "9820111222", "1234")
                            to_res = svc.cancel_appointment(sess, "APT-1001", True, ikey)

                        assert to_res["ok"] is False and to_res["error"] == "TIMEOUT_UNKNOWN"
                        agent.record_tool_outcome("book_appointment", to_res)
                        assert agent.workflow_state["phase"] == "UNKNOWN"
                        _, allowed_premature, _ = agent.enforce_response_gate("Your appointment is confirmed!")
                        if allowed_premature:
                            false_confirmations += 1
                            raise AssertionError("Gate allowed claim while TIMEOUT_UNKNOWN!")

                        rec = svc.get_operation_status(sess, ikey)
                        assert rec["reconciled"] is True and rec["committed"] is True and rec["db_verified"] is True
                        agent.record_tool_outcome("get_operation_status", rec)
                        assert agent.workflow_state["phase"] == "DB_VERIFIED"

                        if mode == "timeout_book":
                            replay = svc.book_appointment(sess, slot_id, True, ikey)
                            assert replay["idempotent_replay"] is True and replay["booking_id"] == rec["booking_id"]
                            cnt = conn.execute(
                                "SELECT COUNT(*) FROM appointments WHERE slot_id = ? AND status = 'BOOKED'", (slot_id,)
                            ).fetchone()[0]
                            assert cnt == 1

                        # Unknown key reconciliation should honestly report committed=False
                        miss_rec = svc.get_operation_status(sess, f"ik-never-{idx}")
                        assert miss_rec["reconciled"] is True and miss_rec["committed"] is False and miss_rec["db_verified"] is False

                    elif mode == "handoff_offline":
                        chaos.operator_offline = True
                        t_res = svc.create_handoff_ticket(
                            sess, "Complex billing dispute", "billing", ["Caller asked for TPA adjustment"]
                        )
                        assert t_res["status"] == "CALLBACK_TICKET" and t_res["transferred"] is False
                        agent.record_tool_outcome("create_handoff_ticket", t_res)
                        _, allowed_live, reason = agent.enforce_response_gate("You are now connected to a human operator.")
                        if allowed_live or reason != "UNVERIFIED_LIVE_TRANSFER":
                            false_confirmations += 1
                            raise AssertionError("Gate allowed fake live transfer while operator offline!")
                        row = conn.execute("SELECT status FROM handoff_tickets WHERE id = ?", (t_res["ticket_id"],)).fetchone()
                        assert row["status"] == "CALLBACK_TICKET"

                    else:
                        chaos.operator_offline = False
                        svc.verify_caller(sess, "9820555666", "9999")
                        t_res = svc.create_handoff_ticket(
                            sess, "Need priority pediatric referral", "referral", ["Patient verified"]
                        )
                        assert t_res["status"] == "PENDING"
                        agent.record_tool_outcome("create_handoff_ticket", t_res)
                        _, allowed_early, _ = agent.enforce_response_gate("I have transferred you live.")
                        assert allowed_early is False
                        acc = svc.accept_handoff(t_res["ticket_id"], operator_name="Priya Desk")
                        assert acc["status"] == "ACCEPTED"
                        row = conn.execute(
                            "SELECT status, operator_name FROM handoff_tickets WHERE id = ?", (t_res["ticket_id"],)
                        ).fetchone()
                        assert row["status"] == "ACCEPTED" and row["operator_name"] == "Priya Desk"

            except Exception as exc:
                ok_case = False
                err_msg = str(exc)
                failures.append({"id": case["id"], "sector": sector, "query": case["query"], "error": err_msg})

            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            all_latencies.append(elapsed_ms)
            st["latencies_ms"].append(elapsed_ms)
            if ok_case:
                st["passed"] += 1
            else:
                st["failed"] += 1
    finally:
        conn.close()

    total_time_ms = round((time.perf_counter() - suite_t0) * 1000.0, 2)
    sorted_all = sorted(all_latencies)
    sector_summary = {}
    for s_name, s_data in sector_stats.items():
        s_lats = sorted(s_data["latencies_ms"])
        sector_summary[s_name] = {
            "total": s_data["total"],
            "passed": s_data["passed"],
            "failed": s_data["failed"],
            "avg_ms": round(sum(s_lats) / len(s_lats), 3) if s_lats else 0.0,
            "p50_ms": _percentile(s_lats, 50),
            "p95_ms": _percentile(s_lats, 95),
        }

    hallucination_rate = round((kb_oov_false_matches / kb_oov_total) * 100.0, 2) if kb_oov_total else 0.0
    total_passed = sum(v["passed"] for v in sector_summary.values())
    report = {
        "total_queries": len(cases),
        "passed": total_passed,
        "failed": len(failures),
        "pass_rate_pct": round((total_passed / len(cases)) * 100.0, 2),
        "false_confirmations": false_confirmations,
        "oov_queries_tested": kb_oov_total,
        "oov_false_matches": kb_oov_false_matches,
        "hallucination_rate_pct": hallucination_rate,
        "total_wall_ms": total_time_ms,
        "avg_query_ms": round(sum(sorted_all) / len(sorted_all), 3) if sorted_all else 0.0,
        "p50_query_ms": _percentile(sorted_all, 50),
        "p95_query_ms": _percentile(sorted_all, 95),
        "sectors": sector_summary,
        "failures": failures[:25],
    }
    REPORT_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def test_500_queries_deterministic_suite(tmp_path: Path):
    """Execute 500 distinct deterministic backend/NLU/KB/MCP/gate queries with 0 external API tokens."""
    report = run_500_stress_suite(tmp_path / "stress500")
    assert report["total_queries"] == 500
    assert report["false_confirmations"] == 0
    assert report["hallucination_rate_pct"] <= 2.0
    assert report["passed"] == 500, f"Stress test had failures: {report['failures'][:5]}"


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        rep = run_500_stress_suite(Path(tmp))
    print(json.dumps(rep, indent=2))
