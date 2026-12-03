# VeriDesk — Proof-Before-Promise AI Voice Concierge

**GDG on Campus VCET · Mini Hackathon (PS-01 · AI Voice Agent)**  
Domain: *Apex Care Clinic, Vasai* (100% synthetic patients, doctors, slots, and KB facts)

VeriDesk separates **conversational fluency** (LiveKit Agents + streaming STT/LLM/TTS) from **authoritative execution** (FastAPI + mounted MCP 2.x Streamable HTTP + SQLite WAL). The agent cannot announce a confirmed booking, reschedule, cancellation, or live transfer unless the backend has verified the outcome in the database during the **current turn**.

---

## Architecture & Guarantees

```text
React + Vite Caller & Operator UI (WebRTC + LiveKit DataChannel)
        │
        ▼
LiveKit Agents Worker (agent/worker.py)
  ├── BYOK Speech/LLM (agent/providers.py): Deepgram ↔ Sarvam, Gemini ↔ Sarvam
  ├── Silero VAD + Local CPU TurnDetector (v1-mini) + Backchannel-safe Barge-in
  ├── Per-Turn Receipt Reset & Response Verification Gate (agent/concierge.py)
  └── MCPToolset (Streamable HTTP + Authorization: Bearer <call_session_token>)
        │
        ▼
FastAPI + Mounted MCP Server (/mcp) (backend/main.py, services.py, analyzer.py)
  ├── Call-scoped identity & ownership boundary (PIN auth; never trusts LLM patient_id)
  ├── SQLite WAL + BEGIN IMMEDIATE + partial UNIQUE index on active BOOKED slots
  ├── Idempotency reconciliation (TIMEOUT_UNKNOWN -> get_operation_status)
  ├── SQLite FTS5 grounded KB with explicit abstention on out-of-KB queries
  ├── Fault-injection controls (slot race, timeout after commit, operator offline)
  └── Controlled self-improvement queue (cluster -> draft diff -> Approve / Rollback)
```

### Key Reliability Controls
- **Zero False Booking Confirmations:** `ClinicConcierge` resets `turn_db_verified` on every new user turn (`on_user_turn_completed`) and intercepts outgoing LLM responses at sentence boundaries (`llm_node` → `enforce_response_gate`) before TTS synthesis.
- **No Double-Booking or Cross-Customer Leaks:** SQLite enforces `UNIQUE(slot_id) WHERE status = 'BOOKED'`; `verify_caller` binds `verified_patient_id` server-side to the MCP `Authorization` Bearer token.
- **Timeout Reconciliation:** `book_appointment` / `reschedule_appointment` / `cancel_appointment` carry an `idempotency_key`. On `TIMEOUT_UNKNOWN`, the agent queries `get_operation_status` rather than blindly retrying.
- **Swappable BYOK Stack (`$0` / Free-Tier Safe):** Uses direct provider plugins (`deepgram`, `google`, `sarvam`, `silero`, local `TurnDetector(version="v1-mini")`) and never touches LiveKit's `$2.50` inference gateway.

---

## Repository Layout

```text
├── pyproject.toml           # Python dependencies & pytest configuration
├── .env.example             # LiveKit, Deepgram, Google AI Studio, Sarvam env vars
├── backend/
│   ├── db.py                # SQLite WAL schema, synthetic seed data, FTS5 KB
│   ├── services.py          # Auth, grounded KB, atomic booking/reschedule/cancel, chaos flags
│   ├── analyzer.py          # Post-call failure clustering -> Approve/Rollback proposals
│   └── main.py              # FastAPI REST APIs + mounted MCP 2.x (/mcp) + SPA serving
├── agent/
│   ├── providers.py         # 1-env-var swappable BYOK STT/TTS/LLM & turn handling
│   ├── concierge.py         # Pruned 6-turn context, per-turn reset & Verification Gate
│   └── worker.py            # LiveKit AgentServer, MCPToolset, live cost & latency telemetry
├── evals/
│   ├── scenarios.yaml       # All 10 standard scenarios + Hinglish & self-corrections
│   ├── test_backend.py      # Zero-token tests (locks, auth, idempotency, MCP, gate, REST)
│   └── test_agent.py        # LiveKit AgentSession.run() 10-scenario suite (RUN_LIVE_EVALS=1)
└── frontend/                # React + Vite + @livekit/components-react 3-panel console
```

---

## Setup & Running Locally

### 1. Configure `.env`
Copy `.env.example` to `.env` and fill in your free-tier BYOK keys:
- `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` (LiveKit Cloud Build plan)
- `DEEPGRAM_API_KEY` (default `SPEECH_PROVIDER=deepgram`)
- `GOOGLE_API_KEY` (default `LLM_PROVIDER=google`; check `https://aistudio.google.com/rate-limit` for your highest-RPD Flash-Lite/Flash model)
- Optional `SARVAM_API_KEY` (set `SPEECH_PROVIDER=sarvam` for Hinglish demo or `LLM_PROVIDER=sarvam` as emergency fallback)

### 2. Start the 3 Processes (Windows PowerShell)
1. **Backend + MCP Server (`/mcp`):**
   ```powershell
   .\.venv\Scripts\uvicorn.exe backend.main:app --host 127.0.0.1 --port 8000
   ```
2. **LiveKit Voice Worker:**
   ```powershell
   .\.venv\Scripts\python.exe -m agent.worker dev
   ```
3. **Frontend Web App** (or open `http://127.0.0.1:8000` directly after `npm run build`):
   ```powershell
   cd frontend
   npm run dev
   ```

---

## Synthetic Test Callers (Demo Only)

| Patient ID | Name | Phone | PIN | Seeded Appointment |
| :--- | :--- | :--- | :--- | :--- |
| `PAT-101` | Aarav Kulkarni | `9820111222` | `1234` | `APT-1001` (Dr. Ananya Mehta) |
| `PAT-102` | Sneha Patil | `9820333444` | `5678` | `APT-1002` (Dr. Rohan Sharma) |
| `PAT-103` | Vikram Joshi | `9820555666` | `9999` | None (clean booking slate) |

---

## Testing & Performance/Cost Measurement

- **Zero-Token Suite (runs locally with 0 LLM/STT/TTS calls):**
  ```powershell
  .\.venv\Scripts\python.exe -m pytest -v
  ```
- **Live 10-Scenario Evaluation (run sparingly to preserve free-tier daily RPD):**
  ```powershell
  $env:RUN_LIVE_EVALS="1"; .\.venv\Scripts\python.exe -m pytest evals/test_agent.py -v
  ```
  Outputs `evals/last_report.json` with task completion rate, `0` false confirmations, and `P50`/`P95` turn latency.
- **Cost Formula:**
  $$\text{Cost per Successfully Resolved Call} = \frac{\sum_{\text{all calls}} (\text{STT} + \text{LLM} + \text{TTS variable cost})}{\text{Count of Resolved Calls}}$$
