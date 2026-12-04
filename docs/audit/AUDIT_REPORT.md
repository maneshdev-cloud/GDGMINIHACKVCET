# VeriDesk (Apex Care Clinic Vasai) — Comprehensive Engineering, Security, Privacy, Voice AI & Reliability Audit Report

**Repository:** `maneshdev-cloud/GDGMINIHACKVCET`  
**Audit Date:** 2026-12-04  
**Token Guardrail Compliance:** **`external_tokens_used = 0`** (0 Gemini, 0 Deepgram, 0 Sarvam, 0 LiveKit Cloud tokens consumed; `agent/worker.py` not started against live external rooms; `RUN_LIVE_EVALS=0`; Promptfoo live `llm-rubric` commented out).

---

## 0. Skills & Audit Tooling Verified

| Capability | Installation / Location | Status |
|---|---|---|
| **Superpowers Engineering Skills** | Installed after manifest inspection to `%USERPROFILE%\.gemini\config\plugins\superpowers` (`7.0.2`, MIT) covering `systematic-debugging`, `test-driven-development`, `verification-before-completion`, `requesting-code-review`, `subagent-driven-development`, `writing-plans` | **Installed & Verified** (`agy` binary absent on Windows host; `antigravity-ide.exe` used plugin layout directly) |
| **Security Audit Skill** | `netresearch/security-audit-skill` (`2.11.14`) installed via `npx skills add ... --skill security-audit --agent antigravity` after inspecting `hooks.json` & `scripts/check_risky_command.py` | **Installed & Verified** (`.agents/skills/security-audit`) |
| **Playwright CLI** | `@playwright/cli@0.1.25` installed globally + `playwright-cli install --skills=agents` | **Installed & Verified** (`.agents/skills/playwright-cli`, `.gitignore` updated with `.playwright-cli/`) |
| **Promptfoo** | `promptfoo@0.126.0` installed globally + zero-token harness (`promptfooconfig.yaml`, `evals/promptfoo_deterministic_provider.py`) | **Installed & Verified** (`12/12` deterministic assertions passing, telemetry/update disabled) |
| **LiveKit Agents Testing API** | Inspected `livekit-agents==1.9.1` in `.venv` (`AgentSession.run`, `mock_tools`, `livekit.agents.testing.fake_job_context`, `livekit.agents.simulation`) | **Verified Compatible** (`evals/test_agent.py` & `evals/test_backend.py`) |
| **Clinic Voice Agent Audit Skill** | Custom project runbook created at `.agents/skills/clinic-voice-agent-audit/SKILL.md` | **Created & Verified** |

---

## 1. System Discovery & Architecture

### End-to-End Execution Path

```text
Browser UI & Mic (frontend/src/App.tsx, Caller.tsx, lib/media.ts)
  ├── WebRTC Audio (echoCancellation/noiseSuppression/autoGainControl via LiveKitRoom)
  └── REST Control & Polling (FastAPI :8000 · TrafficGuardMiddleware + Security Headers)
         │
         ▼
Session Creation & Capability Binding (POST /api/call/start)
  ├── Issues `session_token` (DB row in `call_sessions`)
  └── Issues `call_secret` (in-memory capability returned strictly to originating tab)
         │
         ▼
LiveKit Worker Pipeline (agent/worker.py · BYOK factory agent/providers.py)
  ├── Silero VAD (prewarmed ONNX) + Streaming STT (Deepgram nova-3 / Sarvam saaras:v4)
  ├── Gemini 2.5 Flash-Lite / Sarvam LLM (11 MCP tools over Streamable HTTP /mcp)
  │      └── Bearer <session_token> bound via _MCPBridgeASGI ContextVar
  ├── Domain Services (backend/services.py · immediate_tx + db_lock + idempotency_ops)
  └── SQLite WAL DB (backend/db.py · uq_active_slot_booking + FTS5 kb_fts + PBKDF2 PINs)
         │
         ▼
Pre-TTS Verification Gate (agent/concierge.py :: enforce_response_gate)
  ├── Checks current-turn `db_verified` receipts (EN / HI / Hinglish / Marathi claims)
  ├── Blocks fake live-transfer speech when ticket is CALLBACK_TICKET
  └── Blocks unauthorized clinical dosages/diagnoses & internal PBKDF2 hash strings
         │
         ▼
Streaming TTS + Dual Telemetry Channel -> React UI Ledgers
  ├── POST /api/internal/session/{token}/event (X-Operator-Key) + LiveKit DataPacket
  └── Caller.tsx (ThinkingPill + VoiceAurora + Transcript + CallSummaryCard)
      Ledger.tsx (Action History + Appointments .ics Export + Copy Receipt)
```

### Dead Code / Hygiene Check
- Verified active wiring across all modules (`backend/db.py`, `backend/main.py`, `backend/nlu.py`, `backend/services.py`, `backend/analyzer.py`, `agent/concierge.py`, `agent/providers.py`, `agent/worker.py`).
- Cleaned stale tool list drift in `evals/test_agent.py` (which previously omitted `check_patient_by_phone`, `register_patient`, and optional waitlist parameters on `create_handoff_ticket`).
- Fixed `SettingsModal.tsx` unstable `useEffect` dependency (`onClose` inline function causing form clears every 1.5s background poll).

---

## 2. Core Clinical & Administrative Workflows

| Workflow | Entry & Branching Logic | Persistence & Verification |
|---|---|---|
| **3-Doctor Clinic Roster** | `DOC-MEHTA` (`Dr. Ananya Mehta (MD)`), `DOC-SHARMA` (`Dr. Rohan Sharma (MD)`), `DOC-NAIR` (`Dr. Priya Nair (Specialist)`, alias `kapoor` supported in `backend/nlu.py`) | `list_available_slots` offers same-MD next slot + peer-MD slot (`other_md_slots`) when an MD slot is full |
| **Specialist Waitlist** | When `DOC-NAIR` has zero open slots on requested date (`waitlist_eligible: True`), agent offers priority callback via `create_handoff_ticket(..., intent="specialist_waitlist")` | Stored inside `handoff_tickets.summary_json` with `status="CALLBACK_TICKET"` and `waitlist_logged=True` (zero SQLite schema change) |
| **Phone-First Identity & Registration** | `check_patient_by_phone` checks sanitized 10-digit phone before asking for PIN; branches cleanly between existing caller (`verify_caller`) and new registration (`register_patient` with PBKDF2-SHA256) | Two callers can pick identical 4-digit PINs without collision (`phone` unique index; random 16-byte salt per user) |
| **Settings PIN Reset** | In-page `SettingsModal` enforces **phone + current PIN** unless browser holds active call `call_secret` from `/api/call/start` | Re-hashes via `hash_pin()` (`100,000` PBKDF2-SHA256 iterations); voice requests redirect to Settings |
| **Self-Service Artifacts** | `Ledger.tsx` provides 1-click `.ics` (`VCALENDAR`/`VEVENT`, `TZID=Asia/Kolkata`) download and 1-click formatted receipt copy; `Caller.tsx` renders dismissible `CallSummaryCard` post-call | 100% client-side, verified in Playwright via real Chromium download inspection |

---

## 3. Security, Dependency Hygiene & Privacy Audit

### Standards Evaluated: OWASP Top 10 (2025), OWASP ASVS 5.0, OWASP API Security Top 10 (2023), OWASP LLM Top 10

| Control Area | Finding / Status After Remediation | Evidence |
|---|---|---|
| **Session Capability & PIN Reset Auth** | **Remediated [P0-1]:** Public `/api/overview` previously leaked `active_session_token`, which `App.tsx` passively consumed so anonymous visitors opened Settings in pre-verified mode (`hasPhoneInput: false`) and could call `/api/patient/reset-pin` without `current_pin`. Now requires `call_secret` + active session OR `phone + current_pin`. | `backend/services.py`, `backend/main.py`, `App.tsx`, `SettingsModal.tsx` |
| **Brute-Force Protection & Enumeration** | **Remediated [P1-1]:** Added 5-attempt / 300s lockout on `verify_caller` & `reset_patient_pin` (`PIN_LOCKED` -> HTTP `429 Retry-After`) and uniform `401 INVALID_CREDENTIALS` to eliminate registered-phone enumeration. | `test_p1_pin_bruteforce_lockout_and_reschedule_integrity_guard` |
| **PII Masking on Public Endpoints** | **Remediated [P0-1 / P3-1]:** Stripped raw `summary_json` from public `/api/overview` `handoff_tickets` and masked `caller_phone` -> `caller_phone_masked` (`"******1222"`) unless `X-Operator-Key` is validated; masked `register_patient` return field `phone` -> `phone_last4`. | `test_security_p0_pin_reset_requires_capability_and_scrubs_overview` |
| **Operator Access Control** | `require_operator_key` uses `secrets.compare_digest` across `/api/chaos`, `/api/handoff/*/accept`, `/api/improvements/*`, `/api/demo/reset`, and `/api/internal/*`. | `test_fastapi_rest_endpoints_and_provider_factory` |
| **SQL Injection & Input Bounds** | Zero string-formatted SQL; parameterized `?` bindings throughout; FTS5 tokens double-quoted cleanly; Pydantic bounds on all REST models and MCP args; 1 MB request cap (`413`). | `test_kb_grounding_hinglish_and_abstention`, `test_rate_limiting_and_payload_guard` |
| **Transport / HTTP Headers / CORS** | `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, strict `Referrer-Policy`, `Content-Security-Policy`, and explicit `ALLOWED_ORIGINS` CORS allowlist verified. | `backend/main.py:385-401` |
| **Secret Hygiene** | Regex scan across `backend/`, `agent/`, `evals/`, `frontend/src/`, `frontend/index.html`, `.env.example` found **0 hardcoded keys**; `.env`, `*.db*`, `logs/`, `.playwright-cli/` gitignored. | `Select-String` scan + `test_env_example_has_placeholders_only` |
| **Dependency Risk** | `npm audit --omit=dev` (frontend runtime deps): **0 vulnerabilities**. Full `npm audit` reports 2 dev-only advisories (`esbuild <=0.24.2` moderate, `vite <=6.4.3` high — local dev SSR advisory only). Python `pip-audit` is not installed in `.venv` (dependency inventory captured; no automated Python CVE DB lookup performed offline). | `npm audit --omit=dev` / `npm audit` |

### Privacy Assessment (India DPDP Act 2023 & DPDP Rules 2025 Baseline)
- **Technical Safeguards Present:** Salt+PBKDF2-SHA256 PIN storage (`100k` iterations), server-side patient isolation, masked phone digits in lookup/auth/public overview telemetry, inline Terms & Privacy notice clarifying synthetic test profiles (`PAT-101`..`PAT-103`) and medical boundaries.
- **Human Legal / Governance Sign-Off Still Required Before Production:**
  - Formal **Data Fiduciary Privacy Notice** in clear English + scheduled regional languages with itemised purpose & retention periods before collecting real PII.
  - Explicit Consent / Withdrawal & **Data Principal Rights (Access, Correction, Erasure)** APIs + deletion SLA workflows (`call_events`, `handoff_tickets`, transcripts).
  - Mandatory 72-hour Data Breach Notification SOP, vendor Data Processing Agreements (LiveKit, Deepgram, Google, Sarvam), and Clinical Establishment / Telemedicine legal review. **This engineering audit is not legal certification.**

---

## 4. Multi-Box Testing Summary (Zero-Token)

### 1. White-Box Audit
- Audited locking semantics in `backend/db.py`, `backend/services.py`, `backend/main.py`, `agent/concierge.py`, `agent/worker.py`, `backend/nlu.py`, and `frontend/src/`.
- Confirmed atomic `BEGIN IMMEDIATE` + `uq_active_slot_booking` partial unique index prevents double-booking; discovered & patched missing `_lock_for(conn)` serialization around read queries, `log_call_event`, and `reset_demo`, plus unhandled `IntegrityError` in `reschedule_appointment`.

### 2. Gray-Box Testing (`evals/mock_frontend_test.py --pause 0 --reset`)
- Executed real FastAPI HTTP + Streamable HTTP `/mcp` tool roundtrips + SQLite WAL commits:
  - `/api/health`, `/`, `5173/`, `5173/api/health`, `/api/overview` -> all **`HTTP 200 OK`**.
  - Verified `verify_caller`, `list_available_slots`, `book_appointment` (`APT-4D4CB9`), `force_slot_race` -> `SLOT_TAKEN` -> alternative booking, `force_timeout_after_commit` -> `TIMEOUT_UNKNOWN` -> `get_operation_status` (`APT-7D7BB5`, `reconciled=true`, `committed=true`, `db_verified=true`).
  - SQLite direct RO audit confirmed `primary_slot_count=1`, `alt_slot_count=1`, `session_events=34`, and `external_tokens_used=0`.

### 3. Black-Box Browser Audit (`playwright-cli` against live `:5173` + `:8000`)
- Verified post-remediation in real headless Chromium across **Desktop (`1440×900`)** and **Mobile (`375×812`)**:
  - **Viewport & Layout Lock:** Desktop `scrollW=1440, scrollH=900` (`innerH=900`); Mobile across **Conversation**, **Action History 9**, and **Bookings 3** tabs `scrollW=375, scrollH=812` (`innerH=812`, **0 overflow**).
  - **Navigation & Modals:** Sidebar Collapse/Expand (`64px <-> 248px`), Mobile Nav Drawer open/close, Language Marquee rendering (`English`, `हिन्दी (Hindi)`, `Hinglish`, `मराठी (Marathi)`), Terms & Privacy dialog tabs all passed.
  - **Settings PIN Reset UI:** Opened cleanly in `"Verify Account to Reset PIN"` (`hasPhoneInput: true`) with zero implicit verification from `mock_frontend_test.py`, reset `PAT-103` `9999 -> 4321 -> 9999` displaying `"4-digit PIN updated securely for Vikram Joshi."` both times.
  - **Calendar `.ics` Export:** Clicked `Add to Calendar (.ics)` -> Chromium downloaded `APT-26DE54-appointment.ics`; file verified directly with `BEGIN:VCALENDAR`, `VERSION:2.0`, `BEGIN:VEVENT`, `UID:APT-26DE54@veridesk.local`, `LOCATION:Apex Care Clinic\, Vasai`.
  - **Error Check:** `consoleErrors: []`, `pageErrors: []`, `failedRequests: []` (favicon 404 & 429 poll throttling both eliminated).

---

## 5. Voice AI Pipeline & Safety Guardrails

- **BYOK Configuration (`agent/providers.py`):** Uses direct plugins (`deepgram`, `google`, `sarvam`, `silero`), defaults `PREEMPTIVE_GENERATION=false` to conserve Gemini RPD, falls back cleanly when `SARVAM_API_KEY` is missing.
- **Pre-TTS Gate (`agent/concierge.py`):** Deterministic regex & turn-state verification ensures spoken audio never claims confirmation without current-turn `db_verified === true` across English, Hindi, Hinglish, and Marathi (`बुक झाले`, `कन्फर्म झाले`), blocks fake live transfers on `CALLBACK_TICKET`, blocks direct drug/dosage/diagnostic recommendations (`CLINICAL_ADVICE_BLOCKED`), and blocks PBKDF2 digest leaks (`INTERNAL_SECRET_BLOCKED`).
- **Live Audio Execution Status:** Live STT accent WER, real WebRTC audio barge-in latency, live Deepgram/Sarvam TTFB, and live LLM-as-a-judge tone grading are marked **`SKIPPED (Zero-Token Mode)`** cleanly per task constraints.

---

## 6. Reliability, Concurrency & Resource Protection

- **Concurrency Serialization:** Added `db_lock(conn)` re-entrant locking across `seed_demo_session`, `log_call_event`, service reads, FastAPI read endpoints, and `reset_demo` database handle swapping (`test_p1_concurrent_sqlite_writes_and_event_logging` passes across 6 worker threads).
- **Atomic & Idempotent Writes:** Duplicate booking & reschedule collisions prevented by `immediate_tx`, `WHERE status = 'OPEN'`, `uq_active_slot_booking`, and `idempotency_ops`; timeout reconciliation via `get_operation_status` verified in both unit tests and `mock_frontend_test.py`.
- **Quota & Polling Resilience:** `agent/worker.py` runs `_idle_silence_watcher` (`15s` localized nudge + `15s` farewell + `session.aclose()` / `ctx.room.disconnect()`); backend polling allowance (`RATE_LIMIT_POLL = 360`) + `BASE_POLL_MS = 1500` stops self-inflicted `429` throttling while keeping strict `20/min` limits on `/api/call/start`, `/api/patient`, `/api/chaos`, and `/api/operator`.

---

## 7. Evaluation & Benchmark Ledger (Post-Final-Edit)

| Suite / Tool | Command | Outcome | External Tokens |
|---|---|---|---|
| **Python Bytecode Compile** | `.\.venv\Scripts\python.exe -m compileall -q backend agent evals` | **Passed** (`exit 0`) | `0` |
| **Frontend Typecheck & Build** | `cd frontend && npx tsc --noEmit && npm run build` | **Passed** (`vite build` in `34.96s`, `dist/index.html` + bundles built) | `0` |
| **Full Pytest Suite** | `.\.venv\Scripts\python.exe -m pytest -v` | **27 Passed, 1 Skipped** (21+4 backend/security tests, 500-query deterministic stress suite, scenarios YAML completeness; `test_live_10_scenarios_with_db_assertions` skipped cleanly in Zero-Token Mode) | `0` |
| **Promptfoo Zero-Token Audit** | `promptfoo eval -c promptfooconfig.yaml --no-cache --no-share --no-table` | **12 Passed (100%), 0 Failed, 0 Errors** in `23s` (`maxConcurrency: 1`) | `0` |
| **Gray-Box Simulation** | `.\.venv\Scripts\python.exe evals\mock_frontend_test.py --pause 0 --reset` | **Passed** (`34` events, `2` unique bookings committed & reconciled cleanly) | `0` |
| **Playwright CLI Black-Box** | `playwright-cli run-code --filename=...pw_blackbox_audit.js` | **Passed** (`consoleErrors: []`, `pageErrors: []`, `failedRequests: []`) | `0` |
| **Live LLM / STT / TTS Evals** | `RUN_LIVE_EVALS=1 pytest evals/test_agent.py` & Promptfoo `llm-rubric` | **SKIPPED (Zero-Token Mode)** | `0` |

---

## 8. Remediation Log (P0–P3)

| ID | Severity | Finding & Root Cause | Patch Applied | Regression Verification |
|---|---|---|---|---|
| **P0-1** | **P0 (Critical)** | Public `/api/overview` exposed `active_session_token` & unmasked `summary_json` phone PII; `/api/patient/reset-pin` accepted `session_token` without `current_pin` or caller proof, and `App.tsx` passively bound verified Settings mode to `active_session_token` | Issued private `call_secret` capability solely on `POST /api/call/start`; enforced `call_secret + ACTIVE session` OR `phone + current_pin` on PIN reset; scrubbed `summary_json` & masked caller phones on public `/api/overview`; scoped `App.tsx`/`SettingsModal` verified state strictly to `ownCallSecret` | `test_security_p0_pin_reset_requires_capability_and_scrubs_overview` + Playwright `hasPhoneInput: true` verified |
| **P1-1** | **P1 (High)** | Missing brute-force lockout on 4-digit PIN checks & `404` vs `401` phone enumeration oracle | Added 5-attempt / 300s lockout (`PIN_LOCKED`, HTTP `429`) across `verify_caller` & `reset_patient_pin`; normalized unknown phone vs invalid PIN to uniform `401` | `test_p1_pin_bruteforce_lockout_and_reschedule_integrity_guard` |
| **P1-2** | **P1 (High)** | Shared `sqlite3.Connection` (`check_same_thread=False`) lacked lock synchronization on reads, `log_call_event`, and `reset_demo` | Exported `db_lock(conn)` in `backend/db.py` and serialized DB reads/writes, `log_call_event`, and `reset_demo` handle swaps | `test_p1_concurrent_sqlite_writes_and_event_logging` |
| **P1-3** | **P1 (High)** | Pre-TTS `enforce_response_gate` lacked direct medication/diagnosis block, PBKDF2 secret-leak check, and Marathi confirmation regexes | Added `_UNSAFE_CLINICAL_ADVICE_RE`, `_SECRET_LEAK_RE`, and Marathi confirmation terms (`बुक झाले`, `कन्फर्म झाले`, `रद्द झाले`) in `agent/concierge.py` | `test_p1_concierge_medical_secret_and_marathi_pre_tts_gate` + Promptfoo cases 10–12 |
| **P1-4** | **P1 (High)** | `reschedule_appointment` lacked `AND status = 'OPEN'` check and `sqlite3.IntegrityError` handler | Added `rowcount != 1` guard and `except sqlite3.IntegrityError` returning structured `SLOT_TAKEN` + alternatives | `test_p1_pin_bruteforce_lockout_and_reschedule_integrity_guard` |
| **P1-5** | **P1 (High)** | Frontend dual `1s` polling (`120 req/min`) tripped `RATE_LIMIT_POLL=120` causing `429` console errors & banners under normal browser use | Raised `RATE_LIMIT_POLL` to `360` (`backend/main.py`) and relaxed `BASE_POLL_MS` to `1500ms` (`App.tsx`) | Playwright `failedRequests: []` & `consoleErrors: []` |
| **P1-6** | **P1 (High)** | `SettingsModal` `useEffect([open, activePhoneHint, onClose])` cleared typed PINs & success status banners whenever `1.5s` poll re-rendered `App.tsx` | Stored `onClose` in a ref (`onCloseRef`) and separated form initialization `[open, activePhoneHint]` from keydown listener | Playwright `PAT-103` PIN reset roundtrip (`9999 -> 4321 -> 9999`) |
| **P2-1..3** | **P2 (Medium)** | Missing favicon (`404` console error), accessibility DOM warning in Settings verified view, stale `evals/test_agent.py` tool list, mismatched `UsageIngest` keys in `mock_frontend_test.py`, Promptfoo concurrency default | Added inline SVG favicon (`frontend/index.html`), accessible username input (`SettingsModal.tsx`), synced `test_agent.py` & `mock_frontend_test.py` schemas, added `evaluateOptions.maxConcurrency: 1` | Verified across `vite build`, `promptfoo eval`, `mock_frontend_test.py`, and Playwright |
| **P2-4** | **P2 (Medium)** | Dev-only `esbuild`/`vite` npm audit advisories (0 runtime/prod advisories); `pip-audit` unavailable offline in `.venv` | Documented for scheduled Vite 6/7 upgrade; runtime bundle unaffected (`npm audit --omit=dev` = 0 vulnerabilities) | Audited & documented |
| **P3-1** | **P3 (Low)** | Full India DPDP Act 2023 / DPDP Rules 2025 compliance & telemetry minimization | Masked registered phone return field to `phone_last4`; documented legal-counsel sign-off gates below | Privacy checklist verified |

---

## 9. Production / Pilot Readiness Assessment

### Verdict: **READY FOR CONTROLLED DEMO / STAGING PILOT · PRODUCTION-GATED ON 3 PREREQUISITES**

1. **Controlled Staging / Hackathon Demo Verdict — APPROVED:** Zero external token burn during test automation, all **P0** and **P1** security/concurrency/UI defects remediated cleanly with automated regression tests, **27/27 deterministic pytest checks** (including the 500-query stress suite), **12/12 Promptfoo gate checks**, gray-box MCP+SQLite simulation, and desktop/mobile Playwright checks passing with **0 console or network errors**.
2. **Production Gate Before Serving Real Clinic Patients:**
   - **Infrastructure & Secrets:** Deploy strictly behind **HTTPS/TLS** (required for mobile Safari/Chrome WebRTC mic access), replace demo `OPERATOR_KEY` (`veridesk-op-demo`) with a strong secret, and upgrade Vite dev toolchain during maintenance.
   - **Live Audio & LLM Evals (`RUN_LIVE_EVALS=1`):** Execute real Deepgram/Sarvam STT accent tests, interruption latency verification, and Promptfoo live judge rubric evaluation under real audio/traffic before go-live.
   - **DPDP & Healthcare Legal Sign-Off:** Obtain qualified legal counsel approval for DPDP Data Fiduciary notices, retention/erasure workflows, consent logs, and telemedicine/clinic terms before ingesting real patient PHI/PII.
