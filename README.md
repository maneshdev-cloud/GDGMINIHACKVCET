# VeriDesk — Proof-Before-Promise AI Voice Concierge

**GDG on Campus VCET · Mini Hackathon (PS-01 · AI Voice Agent)**  
Domain: *Apex Care Clinic, Vasai* (100% synthetic patients, doctors, slots, and KB facts; swappable via `CLINIC_PROFILE_PATH`)

VeriDesk separates **conversational fluency** (LiveKit Agents + streaming STT/LLM/TTS) from **authoritative execution** (FastAPI + mounted MCP 2.x Streamable HTTP + SQLite WAL). The agent cannot announce a confirmed booking, reschedule, cancellation, or live transfer unless the backend has verified the outcome in SQLite during the **current turn**.

---

## Architecture & Guarantees

```text
React + Vite Caller & Operator UI (WebRTC + LiveKit DataChannel + Stage Waterfall)
        │
        ▼
LiveKit Agents Worker (agent/worker.py)
  ├── Prewarmed Silero VAD (server.setup_fnc) + CPU TurnDetector (v1-mini)
  ├── Streaming BYOK Pipeline (agent/providers.py): Deepgram ↔ Sarvam, Gemini ↔ Sarvam
  ├── Preemptive LLM Generation (preemptive_tts=False) + Sentence Chunking (EN/HI)
  ├── Prompt-Cache Prefix Anchoring + Compaction + Per-Turn Bilingual Verification Gate
  ├── Non-Blocking Slow-Tool Spoken Ack (>750ms) + Per-Stage Latency Waterfall Telemetry
  └── MCPToolset (Streamable HTTP + Authorization: Bearer <call_session_token>)
        │
        ▼
FastAPI + Mounted MCP Server (/mcp) (backend/main.py, nlu.py, services.py, analyzer.py)
  ├── Multilingual NLU (English / Hinglish / Hindi Devanagari date, time, doctor & intent)
  ├── Call-scoped identity & ownership boundary (PIN auth; never trusts LLM patient_id)
  ├── SQLite WAL + per-connection RLock + BEGIN IMMEDIATE + partial UNIQUE active index
  ├── Idempotency reconciliation (TIMEOUT_UNKNOWN -> get_operation_status)
  ├── Weighted SQLite FTS5 KB with whole-word OOV & medical-advice boundary abstention
  └── Operator-gated Fault Injection, Human Handoff, & Self-Improvement Proposals
```

### Key Reliability Controls
- **Zero False Booking Confirmations:** `ClinicConcierge` resets `turn_db_verified` on every user turn, reconciles `preemptive_generation` strictly against current-turn `FunctionCallOutput` items in `llm_node`, and enforces bilingual English/Hinglish/Hindi `enforce_response_gate` checks at sentence boundaries before TTS synthesis.
- **No Double-Booking or Cross-Customer Leaks:** SQLite enforces `UNIQUE(slot_id) WHERE status = 'BOOKED'` with `BEGIN IMMEDIATE`; `verify_caller` binds `verified_patient_id` server-side to the MCP `Authorization` Bearer token.
- **Timeout Reconciliation:** `book_appointment`, `reschedule_appointment`, and `cancel_appointment` carry an `idempotency_key`. On `TIMEOUT_UNKNOWN`, the agent queries `get_operation_status` rather than creating duplicate rows.
- **Lowest-Latency Optimizations:**
  - `silero.VAD` preloaded once per worker process (`setup_fnc = prewarm`).
  - Streaming Deepgram `nova-3` (`endpointing_ms=150`, `no_delay=True`) / Sarvam `saaras:v4` (`stream_type="fast"`), `google.LLM` (`thinking_config={"thinking_budget": 0}`), and sentence-level TTS streaming (`aura-2` / `bulbul:v4-flash` with `min_buffer_size=35`).
  - `preemptive_generation` enabled with static system prompt anchored byte-identically at index `0` and bulky historical tool outputs compacted cleanly.
  - Per-turn stage waterfall (`STT`, `EOU`, `LLM TTFT`, `MCP/DB`, `TTS TTFB`, `Client 1st-Audio`) streamed into `Ledger.tsx`.

---

## Repository Layout

```text
├── pyproject.toml              # Python dependencies & pytest configuration
├── .env.example                # LiveKit, Deepgram, Google AI Studio, Sarvam env vars
├── backend/
│   ├── db.py                   # SQLite WAL + indexes + DATABASE_URL/CLINIC_PROFILE_PATH config
│   ├── nlu.py                  # Deterministic EN/HI/Hinglish intent, date/time & OOV NLU
│   ├── services.py             # Auth, grounded FTS5 KB, atomic booking/reschedule/cancel, chaos
│   ├── analyzer.py             # Failure clustering -> operator-approved KB/policy proposals
│   └── main.py                 # FastAPI REST + mounted MCP 2.x (/mcp) + security headers
├── agent/
│   ├── providers.py            # 1-env-var swappable BYOK STT/TTS/LLM, VAD & preemptive config
│   ├── concierge.py            # Humanized bilingual prompt, context pruning, slow-tool ack & gate
│   └── worker.py               # Worker prewarm, MCPToolset, waterfall & cost telemetry
├── evals/
│   ├── scenarios.yaml          # 10 E2E voice scenarios (English, Hinglish, faults, privacy)
│   ├── test_backend.py         # Unit/integration tests (locks, auth, MCP, REST, gate, Sarvam fallback)
│   ├── test_500_queries.py     # 500-query offline stress suite across 7 sectors
│   ├── stress_500_report.json  # Summary pass/fail, hallucination rate & local DB timing report
│   └── test_agent.py           # LiveKit AgentSession.run() 10-scenario suite (RUN_LIVE_EVALS=1)
└── frontend/                   # React + Vite + @livekit/components-react 3-panel console
```

---

## Setup & Running Locally

### 1. Configure `.env`
Copy `.env.example` to `.env` and fill in your free-tier BYOK keys:
- `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` (LiveKit Cloud Build plan)
- `DEEPGRAM_API_KEY` (default `SPEECH_PROVIDER=deepgram`)
- `GOOGLE_API_KEY` (default `LLM_PROVIDER=google`; e.g., `gemini-2.5-flash-lite` via Google AI Studio)
- Optional `SARVAM_API_KEY` (set `SPEECH_PROVIDER=sarvam` for Hinglish demo or `LLM_PROVIDER=sarvam` fallback)

### 2. Start the 3 Processes (Windows PowerShell)
1. **Backend + MCP Server (`/mcp`):**
   ```powershell
   .\.venv\Scripts\uvicorn.exe backend.main:app --host 127.0.0.1 --port 8000
   ```
2. **LiveKit Voice Worker:**
   ```powershell
   .\.venv\Scripts\python.exe -m agent.worker dev
   ```
3. **Frontend Web App** (or open `http://127.0.0.1:8000` after `npm run build`):
   ```powershell
   cd frontend
   npm run dev
   ```

---

## 500-Query Deterministic Stress-Test Suite

Run the full zero-token offline suite (including `evals/test_500_queries.py`):
```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

`evals/stress_500_report.json` benchmarks **500 distinct queries** across 7 sectors (`100` create/book, `60` slot conflict & 3 alternatives including concurrent multithreaded SQLite races, `70` reschedule & failure rollback, `60` soft-cancel & ambiguous confirmation guard, `100` EN/HI/Hinglish KB Q&A + OOV/medical-advice abstention, `60` unverified/wrong-PIN/cross-patient/SQLi/oversized security boundary tests, and `50` timeout reconciliation & handoff fallback tests) with **500/500 passed**, **0 false confirmations**, and **0% OOV hallucination**.

---

## Security, Scaling & Cost Model

- **Security:** Mutating operator/chaos/handoff/self-improvement endpoints require `X-Operator-Key` (`OPERATOR_KEY`); `/mcp` enforces validated Bearer tokens (`401` on missing/malformed tokens); SQL queries are 100% parameterized; FTS5 expressions are quoted; HTTP responses include `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, and restricted `ALLOWED_ORIGINS` CORS.
- **Scaling:** Modular BYOK `STT`/`TTS`/`LLM` factory (`agent/providers.py`), thread-serialized WAL transactions (`PRAGMA journal_mode=WAL`, `cache_size=-8000`, `temp_store=MEMORY`), composite SQLite indexes (`slots`, `appointments`, `call_events`), and config-driven `DATABASE_URL` / `CLINIC_PROFILE_PATH`.
- **Variable Cost Breakdown (tracked in `agent/worker.py` `RATE_CARD`):**
  - Deepgram STT: `$0.0077 / min` · Deepgram TTS: `$0.030 / 1k chars`
  - Sarvam STT (`saaras:v4`): `$0.0058 / min` · Sarvam TTS (`bulbul:v4-flash`): `$0.0238 / 1k chars`
  - Gemini Flash-Lite: `$0.075 / 1M` input (`$0.01875 / 1M` cached prefix) · `$0.30 / 1M` output
  - Sarvam LLM fallback: `$0.20 / 1M` input · `$0.60 / 1M` output
  $$\text{Cost per Successfully Resolved Call} = \frac{\sum_{\text{all calls}} (\text{STT} + \text{LLM} + \text{TTS variable cost})}{\text{Count of Resolved Calls}}$$
