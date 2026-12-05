# VeriDesk (Apex Care Clinic Vasai) — Comprehensive Engineering, Security, Privacy, Voice AI & Reliability Audit Report

**Repository:** `maneshdev-cloud/GDGMINIHACKVCET`  
**Audit Date:** 2026-12-05  
**Token Guardrail Compliance:** **`external_tokens_used = 0`** (0 Gemini, 0 Groq, 0 Deepgram, 0 Sarvam, 0 LiveKit Cloud tokens consumed; `agent/worker.py` not started against live external rooms; `RUN_LIVE_EVALS=0`; Promptfoo live `llm-rubric` commented out).

---

## 0. Skills & Audit Tooling Verified

| Capability | Installation / Location | Status |
|---|---|---|
| **Superpowers Engineering Skills** | `%USERPROFILE%\.gemini\config\plugins\superpowers` covering `systematic-debugging`, `test-driven-development`, `verification-before-completion`, `requesting-code-review` | **Verified Loaded & Active** |
| **Security Audit Skill** | `netresearch/security-audit-skill` (`2.11.14`) at `.agents/skills/security-audit/SKILL.md` | **Verified Loaded & Executed** |
| **Playwright CLI** | `@playwright/cli@0.1.25` at `.agents/skills/playwright-cli/SKILL.md` | **Verified Loaded & Executed** |
| **Promptfoo (Zero-Token)** | `promptfoo@0.126.0` with local deterministic harness (`promptfooconfig.yaml`, `evals/promptfoo_deterministic_provider.py`, telemetry & update checks disabled) | **Verified Executed (`14/14` passed)** |
| **Clinic Voice Agent Audit Skill** | `.agents/skills/clinic-voice-agent-audit/SKILL.md` | **Verified Loaded & Followed** |

---

## 1. End-to-End Architecture & Data Flow Diagram (DFD)

```mermaid
flowchart LR
    U["Patient / Doctor Browser<br/>(React 18 · Caller.tsx · Ledger.tsx · DoctorAdmin.tsx)"]
    LK["WebRTC Room & REST<br/>(LiveKitRoom · FastAPI :8000)"]
    AUTH["Auth & Traffic Guard<br/>(TrafficGuardMiddleware · PBKDF2-SHA256<br/>X-Doctor-Token · X-Operator-Key · call_secret)"]
    LLM["Voice AI & 3-Tier Resilience<br/>(Sarvam Saaras STT + Bulbul TTS<br/>Gemini 2.5 -> Groq -> Tier-3 Safe Mode<br/>ProviderCircuitBreaker 60s)"]
    MCP["Streamable HTTP MCP (/mcp)<br/>(Bearer session_token -> _MCPBridgeASGI)"]
    SVC["Domain Services<br/>(backend/services.py · immediate_tx · db_lock)"]
    DB[("SQLite WAL DB (veridesk.db)<br/>uq_active_slot_booking · idempotency_ops<br/>callback_tickets · handoff_tickets · kb_fts")]
    GATE["Pre-TTS Response Gate<br/>(agent/concierge.py :: enforce_response_gate<br/>EN / HI / Hinglish / MR)"]
    TEL["Live Telemetry & UI Pinning<br/>(segment_id · final · language_detected<br/>ResizeObserver · .ics Export)"]

    U -->|"Audio + REST + Doctor Login"| LK
    LK -->|"Rate Limit · 1MB Cap · CSP"| AUTH
    AUTH -->|"Session Bound"| LLM
    LLM <-->|"12 Narrow MCP Tools"| MCP
    MCP -->|"Server-Owned patient_id"| SVC
    SVC <-->|"Atomic Tx + WAL"| DB
    LLM -->|"Candidate Speech"| GATE
    GATE -->|"Verified Audio + Text"| TEL
    DB -->|"Receipts & Ticket Statuses"| TEL
    TEL -->|"Expanding Bubbles & Ledgers"| U
```

### Module Hygiene & Coverage Check
- Verified active wiring across `backend/db.py`, `backend/main.py`, `backend/services.py`, `backend/nlu.py`, `backend/analyzer.py`, `agent/concierge.py`, `agent/fallbacks.py`, `agent/providers.py`, `agent/worker.py`, and `frontend/src/`.
- Confirmed standardized ticket statuses (`PENDING` / `RESOLVED`) with startup migration in `backend/db.py` (`_migrate_tickets_schema`) and analyzer/count compatibility (`summarize_ticket_counts`) for legacy `CALLBACK TICKET` / `ACCEPTED` fixture rows.
- Confirmed zero hardcoded secrets across `backend/`, `agent/`, `evals/`, `frontend/src/`, `.env.example`, and cleaned `.playwright-cli/` scratch artifacts.

---

## 2. Database, Schema & Concurrency Audit

| Control | Implementation Details | Status |
|---|---|---|
| **WAL & Foreign Keys** | `PRAGMA journal_mode=WAL;`, `PRAGMA foreign_keys=ON;`, `PRAGMA busy_timeout=5000;` | **Verified** |
| **Serialization & Atomic Writes** | Re-entrant per-connection `db_lock(conn)` + `immediate_tx(conn)` (`BEGIN IMMEDIATE`) across shared `check_same_thread=False` handles, reads, `log_call_event`, and `reset_demo` | **Verified (fixed missed lock in `/api/overview`)** |
| **Double-Book & Idempotency Guards** | Partial unique index `uq_active_slot_booking ON appointments(slot_id) WHERE status = 'BOOKED'`, `WHERE status = 'OPEN'`, and `idempotency_ops` table + `get_operation_status` | **Verified** |
| **Password & PIN Hashing** | Randomized 16-byte salt `pbkdf2_sha256` (`100,000` iterations) for caller 4-digit PINs (`patients.pin`) and doctor admin passwords (`doctors.admin_password_hash`) | **Verified** |
| **Ticket Schema & Migration** | `callback_tickets` enforces `CHECK(status IN ('PENDING', 'RESOLVED'))`; `_migrate_tickets_schema` normalizes legacy `CALLBACK TICKET` / `ACCEPTED` rows to `PENDING` cleanly on startup | **Verified** |

---

## 3. Security & Privacy Audit (`security-audit` · OWASP Top 10 · API Top 10 · LLM Top 10)

| Control Area | Assessment & Verification | Evidence |
|---|---|---|
| **Authentication & Capability Scoping** | `X-Doctor-Token` protects `/api/admin/doctor/*`; `X-Operator-Key` (`secrets.compare_digest`) protects operator/chaos/internal routes; `/mcp` binds `Bearer <session_token>`; `/api/patient/reset-pin` requires `call_secret + active session` OR `phone + current_pin` | `backend/main.py`, `backend/services.py` |
| **IDOR / Cross-Patient Isolation** | `verify_caller`, `list_my_appointments`, `book_appointment`, `reschedule_appointment`, `cancel_appointment` enforce ownership solely against server-side `verified_patient_id`; Doctor Admin `PATCH /api/admin/doctor/tickets/{id}` rejects other doctors with HTTP `403 FORBIDDEN_OTHER_DOCTOR` | `test_auth_and_cross_patient_denial`, `test_doctor_admin_auth_dashboard_profile_and_tickets` |
| **Brute-Force & Rate Limiting** | 5-attempt lockout on patient PIN (`300s`, HTTP `429`) and doctor login (`60s`, HTTP `429`), plus per-IP sliding-window `TrafficGuardMiddleware` (`RATE_LIMIT_DOCTOR_LOGIN=5`, `RATE_LIMIT_STRICT=20`, `RATE_LIMIT_POLL=360`, 1 MB body limit -> `413`) | `test_rate_limiting_and_payload_guard`, `test_doctor_admin_auth_dashboard_profile_and_tickets` |
| **HTTP Security Headers & Error Sanitization** | `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, CSP updated to permit Google Fonts (`fonts.googleapis.com`, `fonts.gstatic.com`) while keeping `script-src 'self'; object-src 'none'`; global `@app.exception_handler(Exception)` returns sanitized JSON `500` without tracebacks | `test_audit_remediations_csp_sanitized_500_marathi_gate_and_session_pruning` |
| **Dependencies & Secrets** | `npm audit --omit=dev` -> **0 runtime vulnerabilities** (`vite`/`esbuild` dev-only advisories remain local dev toolchain only); source regex secret scan -> **0 leaks** | `npm audit --omit=dev`, `test_env_example_has_placeholders_only` |
| **Privacy & DPDP Baseline** | Phone numbers masked on public telemetry (`caller_phone_masked`, `phone_last4`); clinical/legal disclaimers active in `LegalModal.tsx`. Pre-production launch still requires formal clinic Data Fiduciary notices, Data Principal erasure workflows, and legal sign-off (engineering audit ≠ legal certification) | `LegalModal.tsx`, `backend/main.py` |

---

## 4. Voice AI Resilience & Safety Guardrails

- **Unified Multilingual Voice & 3-Tier Circuit Breaker (`agent/providers.py`, `agent/fallbacks.py`):** Configured Sarvam `saaras:v4` + locked single-speaker `bulbul:v4` (`simran_enhi_customer`) across `EN / HI / Hinglish / MR` with Deepgram fallback, plus 60s `ProviderCircuitBreaker` driving **Tier 1 (Gemini 2.5 Flash-Lite) -> Tier 2 (Groq Llama 3.3 / fallback LLM) -> Tier 3 (Zero-Token Safe-Mode DB Callback Ticket)**.
- **Pre-TTS Gate (`agent/concierge.py :: enforce_response_gate`):** Enforces per-turn `db_verified` receipts before confirming bookings/reschedules/cancellations (`NO_CURRENT_TURN_DB_RECEIPT`), blocks fake live transfers on `CALLBACK_TICKET` / `PENDING` (`UNVERIFIED_LIVE_TRANSFER`), blocks clinical dosing/diagnoses (`CLINICAL_ADVICE_BLOCKED`), and blocks hash leaks (`INTERNAL_SECRET_BLOCKED`) across **English, Hindi, Hinglish, and now localized Marathi (`mr`)**.
- **Real-Time Multilingual Streaming UX (`backend/nlu.py`, `agent/worker.py`, `Caller.tsx`, `index.css`):** Emits interim/final `segment_id` + `language` + `language_detected` telemetry, transitions the Voice Stage dynamic pill smoothly across `English` ↔ `Hinglish` ↔ `हिन्दी (Hindi)` ↔ `मराठी (Marathi)`, updates live speech bubbles in-place with relaxed Devanagari line-height (`1.72` + `Noto Sans Devanagari`), and maintains zero-stuck bottom-pinned `ResizeObserver` scrolling with `"Jump to latest"` floating recovery pill on desktop & mobile.
- **Live Audio Execution Status:** Live Deepgram/Sarvam STT audio WER, WebRTC barge-in timing, and live LLM-as-a-judge rubric runs are explicitly **`SKIPPED (Zero-Token Mode)`**.

---

## 5. Remediation Log (Issues Found & Auto-Fixed in This Pass)

| ID | Severity | Finding & Root Cause | Fix Applied | Verification |
|---|---|---|---|---|
| **AUD-P1-1** | **P1 (High)** | FastAPI `Content-Security-Policy` omitted `https://fonts.googleapis.com` (`style-src`) and `font-src 'self' https://fonts.gstatic.com data:`, blocking `Plus Jakarta Sans` & `Noto Sans Devanagari` on FastAPI production build (`http://127.0.0.1:8000/`) | Added Google Fonts origins cleanly while keeping `script-src 'self'; object-src 'none'; frame-ancestors 'none'` | `test_audit_remediations_csp_sanitized_500_marathi_gate_and_session_pruning` + Playwright `:8000/` check |
| **AUD-P1-2** | **P1 (High)** | `overview()` in `backend/main.py` called `summarize_ticket_counts(conn)` outside `with db_lock(conn):` on shared `check_same_thread=False` SQLite connection | Moved `summarize_ticket_counts(conn)` cleanly inside `with db_lock(conn):` | Inspected + full `pytest` concurrency checks |
| **AUD-P1-3** | **P1 (High)** | `TranscriptFeed` in `Caller.tsx` matched later-turn `doctor_cards` events onto the preceding conversation turn (`triggerEventMs[ei] <= nextTs`), rendering **duplicate (6 vs 3)** Doctor Card decks when a new turn requested doctor selection | Tightened attachment window so `triggerEvent` binds solely to the active turn's response (`evMs <= entry.timestampMs + 2500 || idx === entries.length - 1`) | Playwright Black-Box confirmed **strictly 3** clickable Doctor Cards + `Selected` transition |
| **AUD-P1-4** | **P1 (High)** | Shrinking viewport from Desktop (`1440×900`) to Mobile (`375×812`) caused passive `onScroll` layout height shifts to misclassify wrapped height increase as intentional user scroll-up (`dist=350`) before `ResizeObserver` ran | Added layout-shift vs user-scroll-up detection (`metricsRef`) + `clientHeight === 0` mobile-tab guard + window resize re-pin inside `TranscriptFeed` | Playwright verified bottom pin (`dist <= 24px`) after resize & mobile `"Jump to latest"` |
| **AUD-P2-1** | **P2 (Medium)** | Missing global sanitized HTTP `500` exception handler in `backend/main.py` | Added `@app.exception_handler(Exception)` returning generic JSON `500` without tracebacks | `test_audit_remediations_csp_sanitized_500_marathi_gate_and_session_pruning` |
| **AUD-P2-2** | **P2 (Medium)** | Marathi (`caller_language == "mr"`) Pre-TTS gate caught unverified claims & clinical advice but fell back to English wording instead of Marathi | Added localized Marathi phrases across all Pre-TTS safety & verification branches in `agent/concierge.py` | `test_audit_remediations_...` (`डेटाबेस`, `१०८`) |
| **AUD-P2-3** | **P2 (Medium)** | In-memory `_doctor_sessions` lacked lazy expired-token pruning during login; Doctor Admin `<form>` triggered Chromium password-form username accessibility hint | Added expired session pruning (`len >= 64`) in `backend/services.py`; added hidden `autoComplete="username"` input synced with `#doc-login-select` in `DoctorAdmin.tsx` | Unit test + Playwright `consoleErrors: []` across desktop/mobile |

---

## 6. Verification & Execution Summary (Post-Final-Edit, `external_tokens_used = 0`)

| Check | Outcome | External Tokens |
|---|---|---|
| **Python Compile (`compileall backend agent evals`)** | **Passed (`exit 0`)** | `0` |
| **Full Pytest Suite (`.venv\Scripts\python.exe -m pytest -v`)** | **33 Passed, 1 Skipped** (includes 500-query stress suite + all security, concurrency, multilingual, and audit tests; live LLM suite skipped cleanly) | `0` |
| **Frontend Check & Build (`tsc --noEmit && npm run build`)** | **Passed (`exit 0`, Vite build `dist/index.html`)** | `0` |
| **Promptfoo Zero-Token Audit (`promptfoo eval`)** | **14 Passed (100%), 0 Failed, 0 Errors** (`11s`) | `0` |
| **Gray-Box Simulation (`evals/mock_frontend_test.py --pause 0 --reset`)** | **Passed** (`50` events across EN -> Hinglish -> HI -> MR streaming `segment_id` chunks, `primary_slot_count=1`, `alt_slot_count=1`) | `0` |
| **Black-Box Playwright (`1440×900` Desktop & `375×812` Mobile on `:8000` + `:5173`)** | **Passed (`0` console errors, `0` page errors, `0` failed requests, `0` overflow)** — verified 3-column alignment, 64px collapsed sidebar, ThinkingPill contrast scrim, Doctor Admin Panel login/tabs, 3 clickable Doctor Cards, `.ics` download, Terms/Privacy modal, live language transitions, in-place streaming bubbles, and `ResizeObserver` + `"Jump to latest"` scroll recovery | `0` |
| **Live External STT / TTS / LLM Judge Runs** | **SKIPPED (Zero-Token Mode)** | `0` |
