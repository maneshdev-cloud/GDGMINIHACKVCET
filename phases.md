# VeriDesk — Production-Readiness Audit & 22-Hour Execution Plan

**Audit Timestamp:** Dec 3, 2026 ~12:15 PM IST  
**Submission Deadline:** Dec 4, 2026, 10:30 AM IST (~22 hours remaining)  
**Operating Constraints:** Solo developer · \$0 free-tier budget · Browser WebRTC web app · Protect Gemini daily RPD (resets 1:30 PM IST, after deadline)

---

## Execution Phases (~22 Hours Remaining)

### Phase 1: Security & Authorization Audit (Target: Hours 0–2)
- [x] Verify call-scoped MCP identity boundary (`verify_caller` + `Authorization: Bearer <session_token>`); confirm zero tools or REST mutation endpoints accept an LLM-supplied `patient_id`.
- [x] Reject missing/empty Bearer tokens on `/mcp` with `401 Unauthorized` instead of silently falling back to a shared `"demo-session"`.
- [x] Protect mutating operator endpoints (`/api/chaos`, `/api/handoff/{id}/accept`, `/api/improvements/*`, `/api/demo/reset`) and internal telemetry ingestion (`/api/internal/*`) via lightweight `X-Operator-Key` verification (`OPERATOR_KEY`, constant-time `secrets.compare_digest`) + 1-click **"Unlock Operator"** control in `Operator.tsx`.
- [x] Restrict CORS origins (`ALLOWED_ORIGINS` defaulting to localhost/127.0.0.1 Vite & FastAPI ports instead of `*`).
- [x] Add Pydantic bounds (`min_length`, `max_length`, `ge=0`) on REST payloads and MCP inputs, quote FTS5 terms against operator syntax injection (`"term"*`), and confirm 100% parameterized SQLite queries.
- [x] Add HTTP security headers middleware (`Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`).

### Phase 2: Workflow, State Machine & Feasibility Audit (Target: Hours 2–4)
- [x] Confirm **zero** calls to `inference.STT`, `inference.LLM`, or `inference.TTS` in `agent/providers.py` and `agent/worker.py` (strictly BYOK `deepgram`, `sarvam`, `google`, `silero`, and local CPU `TurnDetector(version="v1-mini")`).
- [x] Disable `preemptive_generation` (`{"enabled": False}`) so speculative turns never double-burn Gemini free-tier RPD or race `reset_for_new_turn()`.
- [x] Fix `on_user_turn_completed` in `agent/concierge.py` so `turn_ctx.items[:]` is mutated in place (ensuring the *current* generation—not just subsequent turns—receives the pruned 6-turn history + compact `workflow_state` snapshot).
- [x] Guard `immediate_tx(conn)` in `backend/db.py` with a per-connection `threading.RLock()` so concurrent FastAPI threadpool requests never collide on SQLite transactions.
- [x] Strengthen `enforce_response_gate` regex to catch contractions (`I've booked`, `we've confirmed`, `you're rescheduled`) while preserving `turn_db_verified` per-turn reset and safe clarifying questions.
- [x] Verify all 3 workflows (`book`, `reschedule`, `cancel`), KB abstention, `force_slot_race` (3 alternatives in same payload), `force_timeout_after_commit` (`get_operation_status` reconciliation with 0 duplicates), and `reschedule_appointment` rollback preservation.
- [x] Confirm `RUN_LIVE_EVALS=1` gating keeps all automated `pytest` runs at 0 LLM/STT/TTS tokens until deliberately triggered.

### Phase 3: Frontend Polish & Accessibility — WCAG AA (Target: Hours 4–7)
- [x] Keep the app immediately usable with **no blocking splash screen**; add a clean Ready-to-Call reference bar with 1-click synthetic caller selector/copy pills (`PAT-101 · PIN: 1234`, `PAT-102 · PIN: 5678`, `PAT-103 · PIN: 9999`).
- [x] Add 1-click **"Unlock Operator"** / **"Lock"** toggle in `Operator.tsx` gating chaos toggles, handoff accept, DB reset, and self-improvement approve/rollback via `X-Operator-Key`.
- [x] Fix WCAG AA contrast across buttons (`#0369a1` primary button ≥ 4.5:1), muted labels (`#b6c4d8`), and status pills (`DB_VERIFIED`, `UNKNOWN`, `SLOT_TAKEN`, `CALLBACK_TICKET`).
- [x] Enforce semantic landmarks (`<header>`, `<main>`, `<section aria-labelledby>`), keyboard `:focus-visible` rings, `role="tablist"`/`role="tab"`, `role="switch"`/`aria-checked`, `aria-live="polite"` on live transcript and Action Ledger updates, `aria-label` on icon controls, and clean laptop/mobile scroll & responsiveness.

### Phase 4: Live Audio, Hinglish & Chaos Verification (Target: Hours 7–15)
- [ ] Populate `.env` with real BYOK keys (`LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `DEEPGRAM_API_KEY`, `GOOGLE_API_KEY`, `SARVAM_API_KEY`) and confirm Gemini Flash-Lite RPM/RPD in AI Studio.
- [ ] Run a focused 5–10 minute live headphone mic verification covering:
  - English booking + explicit read-back confirmation
  - Mid-sentence barge-in (*"Wait, actually make it Saturday"*) vs. backchannel (*"mm-hmm"*)
  - Scenario 7 Hinglish speech check (`SPEECH_PROVIDER=sarvam` with `saaras:v4` + `bulbul:v4-flash`)
  - Live Chaos toggles (`Simulate Slot Race`, `Simulate Timeout After Commit`, `Operator Offline` + `Accept & Join`)
  - Measure real browser client-perceived `P50`/`P95` turn latency.

### Phase 5: Final Eval Report (`last_report.json`) & Demo Recording (Target: Hours 15–22)
- [ ] Run `RUN_LIVE_EVALS=1` across `evals/test_agent.py` (1–2 deliberate full runs max to stay well inside daily RPD) to generate `evals/last_report.json` with task completion %, `0` false confirmations, and `P50`/`P95` latency.
- [ ] Capture `Cost per Successfully Resolved Call` across all recorded calls and document exact numbers in `README.md`.
- [ ] Record a crisp backup walkthrough video (by ~8:00 AM IST, 2.5 hours before submission) showing: live booking, forced slot-race recovery, timeout reconciliation, Hinglish toggle, human handoff, and operator-approved KB improvement.

---

## Audit Findings & Fix Log

| ID | Area | Finding | Fix Applied | Status |
| :--- | :--- | :--- | :--- | :--- |
| **A1** | Security | Mutating operator/chaos/improve/reset/internal routes had no auth check | Added `X-Operator-Key` (`OPERATOR_KEY`) FastAPI dependency + 1-click Operator unlock UI | Fixed |
| **A2** | Security | `/mcp` defaulted missing `Authorization` header to `"demo-session"` | Rejected missing/non-Bearer `/mcp` requests with `401 Unauthorized` | Fixed |
| **A3** | Security | Wildcard CORS (`allow_origins=["*"]`) and missing security headers | Restricted CORS to `ALLOWED_ORIGINS` and added CSP, `X-Frame-Options`, `nosniff`, `Referrer-Policy` | Fixed |
| **A4** | Security | Unbounded REST fields and unquoted FTS5 terms (`OR`/`AND`/`NEAR`) | Added Pydantic `Field` constraints + quoted `"term"*` FTS5 expressions | Fixed |
| **B1** | Feasibility | `AgentSession` `preemptive_generation` defaults to `True` (extra Gemini RPD burn + turn reset race) | Explicitly set `"preemptive_generation": {"enabled": False}` in `providers.py` | Fixed |
| **B2** | Feasibility | `on_user_turn_completed` pruned `self._chat_ctx` via `update_chat_ctx` without mutating `turn_ctx` for the active turn | Mutated `turn_ctx.items[:] = pruned.items` in place + pruned bulky older tool outputs | Fixed |
| **B3** | Feasibility | Single shared `sqlite3.Connection` lacked a Python lock around `BEGIN IMMEDIATE` across FastAPI threads | Added per-connection `threading.RLock()` inside `immediate_tx` in `backend/db.py` | Fixed |
| **C1** | Workflow | `enforce_response_gate` regex missed contractions (`I've booked`, `you're rescheduled`) | Expanded `_MUTATION_CLAIM_RE` with contractions and bare booking-code claims while preserving safe questions | Fixed |
| **D1** | Frontend | Primary button contrast (`#0284c7`), muted labels, missing `aria-live` / `role="switch"` / caller quick-copy / operator unlock | Upgraded WCAG AA contrast, added landmarks, focus rings, `aria-live="polite"`, 1-click caller chips, and Operator unlock | Fixed |

- **Phase 6: 500-Query Deterministic Stress Test, Bilingual Upgrade & Latency Waterfall (Completed)**
  - [x] Added multilingual deterministic NLU & OOV/medical-boundary parser ([backend/nlu.py](backend/nlu.py)) wired into weighted SQLite FTS5 KB search and EN/HI/Hinglish slot resolution ([backend/services.py](backend/services.py)).
  - [x] Upgraded `agent/concierge.py`, `agent/providers.py`, and `agent/worker.py` with `silero.VAD` prewarm (`server.setup_fnc = prewarm`), `preemptive_generation` (`preemptive_tts=False`) safe with current-turn `chat_ctx` receipt verification, `thinking_budget=0` for Gemini TTFT, byte-identical static system prompt prefix + older tool payload compaction, Hinglish/Hindi Response Verification Gate rules, non-blocking slow-tool spoken ack (>750ms), and per-stage `STT → EOU → LLM TTFT → MCP/DB → TTS TTFB` telemetry.
  - [x] Added per-stage Latency Waterfall & Client First-Audio display to `Ledger.tsx` and `Caller.tsx` backed by `/api/overview`.
  - [x] Built and ran 500-query deterministic stress suite ([evals/test_500_queries.py](evals/test_500_queries.py) -> [evals/stress_500_report.json](evals/stress_500_report.json)): **500/500 passed (100%)**, **0 false confirmations**, **0/40 OOV hallucinations (0%)**.

---

## Verification Snapshot (Post-Fix)
- **Zero-Token Python Suite (`.\.venv\Scripts\python.exe -m pytest -v`):** Run after final edits; includes all backend/MCP/gate unit tests and the 500-query stress test.
- **Frontend Production Build (`cd frontend; npm run build`):** `tsc -b && vite build` clean production bundle.
