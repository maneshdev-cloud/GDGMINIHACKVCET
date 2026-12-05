# VeriDesk — Proof-Before-Promise AI Voice Receptionist

**GDG on Campus VCET · Mini Hackathon (PS-01 · AI Voice Agent)**  
Domain: *Apex Care Clinic, Vasai* (100% synthetic patients, doctors, appointment slots, and knowledge base — cleanly swappable via `CLINIC_PROFILE_PATH`).

VeriDesk strictly separates **conversational voice AI** (LiveKit Agents + streaming STT/LLM/TTS) from **authoritative database execution** (FastAPI + mounted MCP 2.x Streamable HTTP + SQLite WAL). The AI concierge can never announce a confirmed appointment, reschedule, cancellation, or live transfer unless SQLite verifies the database commit during the **current turn**.

---

## 1-Minute Setup (Windows PowerShell)

### 1. Environment & Virtualenv
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Copy-Item .env.example .env   # Fill LiveKit / Deepgram / Google / Sarvam / Groq keys for live audio
```

### 2. Run Zero-Token Verification (0 External API Tokens)
```powershell
# Compile check + full offline pytest suite (10 rubric scenarios + security + 500-query stress test)
.\.venv\Scripts\python.exe -m compileall -q backend agent evals
.\.venv\Scripts\python.exe -m pytest -v

# Promptfoo deterministic guardrail evaluation (14 assertions, 0 external LLM calls)
promptfoo eval --no-cache
```

### 3. Boot Backend, UI, and Voice Worker
```powershell
# Terminal 1 — FastAPI REST + Mounted MCP Server (:8000)
.\.venv\Scripts\python.exe -u -m uvicorn backend.main:app --host 127.0.0.1 --port 8000

# Terminal 2 — React + Vite Studio UI (:5173)
cd frontend; npm install; npm run dev

# Terminal 3 — LiveKit Voice Worker (only needed when speaking via live microphone)
.\.venv\Scripts\python.exe -m agent.worker dev
```

Or run the **zero-token live UI + SQLite E2E demo simulator** cleanly against servers `:8000` and `:5173`:
```powershell
.\.venv\Scripts\python.exe evals\mock_frontend_test.py --pause 1.5 --reset
```

---

## Architecture & 6-Layer Voice Pipeline

```text
Layer 1 · Patient & Doctor Browser (frontend/src/)
   ├── WebRTC Call Stage, Mute / Hold Controls, Dynamic EN/HI/Hinglish/MR Language Pill
   ├── Interactive Chat Doctor Cards + Right-Panel Credentials & Live Open-Slot Badges
   └── Secure Doctor Admin Portal (X-Doctor-Token · Profile, Bookings & Callback Tickets)
          │
          ▼
Layer 2 · LiveKit Room & Edge Transport (LiveKit Cloud / FastAPI :8000)
   ├── Prewarmed Silero VAD (agent/worker.py) + CPU TurnDetector (v1-mini)
   └── Sliding-Window TrafficGuardMiddleware + 1 MB Body Cap + CSP Headers
          │
          ▼
Layer 3 · Unified Multilingual Speech & 3-Tier Circuit Breaker (agent/providers.py, fallbacks.py)
   ├── Unified Sarvam Saaras STT + Bulbul TTS (single consistent voice across EN ↔ HI ↔ MR)
   ├── Automatic Speech Fallback (Sarvam ↔ Deepgram) via ProviderCircuitBreaker (60s window)
   └── LLM Tiered Resilience: Gemini 2.5 Flash-Lite → Groq Llama 3.3 → Tier-3 Safe Mode Callback
          │
          ▼
Layer 4 · Prompt-Cached Concierge & Proof-Before-Promise Gate (agent/concierge.py)
   ├── Anchored System Prompt (4x cached-prefix discount) + History Compaction + Hold-Aware TTS
   └── Per-Turn Pre-TTS Response Gate (EN / HI / Hinglish / MR): strips unverified confirmations
          │
          ▼
Layer 5 · Mounted MCP 2.x Server (/mcp) & Multilingual NLU (backend/main.py, nlu.py)
   ├── Call-Scoped Bearer Token -> Verified Patient ID (never trusts LLM patient_id)
   └── EN / Hinglish / Devanagari Date & Time Parser (e.g. "kal" vs "parso", "ruk ruk" abort)
          │
          ▼
Layer 6 · Authoritative SQLite WAL Storage & Self-Improving Analyzer (backend/db.py, services.py, analyzer.py)
   ├── BEGIN IMMEDIATE + Partial UNIQUE Slot Index + Idempotency Reconciliation + Weighted FTS5 KB
   └── Analyze Gaps → Cluster Themes → Draft Fix → Generate Test → Validate Draft → Approve / Rollback
```

---

## Judging Criteria & Grand Prize Alignment Checklist

| Judging Criterion | VeriDesk Implementation | Primary Code & Verification |
|---|---|---|
| **1. Grounded Accuracy & Low Hallucination (`<= 2%`)** | Weighted SQLite FTS5 KB with whole-word OOV & medical-advice abstention (`OUT_OF_KB`, `MEDICAL_ADVICE_BOUNDARY`), plus `0.0%` OOV hallucination across `40` stress OOV queries. | [services.py](backend/services.py), [nlu.py](backend/nlu.py), [test_500_queries.py](evals/test_500_queries.py) |
| **2. Transactional Reliability & Fault Tolerance** | `BEGIN IMMEDIATE`, `UNIQUE(slot_id) WHERE status = 'BOOKED'`, idempotent `TIMEOUT_UNKNOWN -> get_operation_status`, `SLOT_TAKEN` 3-alternative recovery, and `ProviderCircuitBreaker` 3-tier fallback. | [services.py](backend/services.py), [fallbacks.py](agent/fallbacks.py), [test_10_scenarios.py](evals/test_10_scenarios.py) |
| **3. Conversational Quality, Barge-In & Multilingual UX** | Single-voice Sarvam Saaras + Bulbul for EN ↔ HI ↔ Hinglish ↔ Marathi code-switching, `"ruk ruk, parso kar do"` mid-booking abort handling, expanding live speech bubbles, Mute & Hold controls, and Devanagari typography. | [concierge.py](agent/concierge.py), [Caller.tsx](frontend/src/components/Caller.tsx), [Ledger.tsx](frontend/src/components/Ledger.tsx) |
| **4. Security, Privacy & Access Control** | Server-side PIN lockout (`429`), PBKDF2-SHA256 `100k` hashes (`patients.pin`, `doctors.admin_password_hash`), MCP Bearer scoping, cross-patient/cross-doctor IDOR denial (`403`), `X-Operator-Key` / `X-Doctor-Token`, and strict CSP/sanitized 500s. | [db.py](backend/db.py), [main.py](backend/main.py), [test_backend.py](evals/test_backend.py) |
| **5. End-to-End Doctor & Patient Workflow** | Interactive doctor selection cards synced with **Our Doctors** live slot counts (`X open`), `.ics` calendar export, real-time `CANCELLED` sync across all UI surfaces, and authenticated Doctor Admin Console for schedule/profile/ticket triage (`PENDING` / `RESOLVED`). | [DoctorAdmin.tsx](frontend/src/components/DoctorAdmin.tsx), [Ledger.tsx](frontend/src/components/Ledger.tsx), [mock_frontend_test.py](evals/mock_frontend_test.py) |
| **6. Latency, Unit Economics & Cost Visibility** | Headline **Cost per Successfully Resolved Call** combining `STT + LLM (cached prefix) + TTS + LiveKit WebRTC` (`$0.023–$0.028` modeled / `$0` free-tier), `task_completion_rate_pct`, and per-stage latency waterfall in `MetricsPanel.tsx`. | [worker.py](agent/worker.py), [MetricsPanel.tsx](frontend/src/components/MetricsPanel.tsx), [PERFORMANCE_AND_COST_REPORT.md](docs/PERFORMANCE_AND_COST_REPORT.md) |
| **7. Verification Depth & Reproducibility** | Explicit zero-token S01–S10 rubric suite (`evals/test_10_scenarios.py`), `500`-query stress test (`100%` pass), unit/security suite (`evals/test_backend.py`), Promptfoo deterministic assertions (`14/14`), and live mock Playwright UI simulation. | [test_10_scenarios.py](evals/test_10_scenarios.py), [test_backend.py](evals/test_backend.py), [promptfooconfig.yaml](promptfooconfig.yaml) |
| **Grand Prize · Self-Improving Voice Loop** | 6-step closed loop: **Analyze** misses/errors/`PENDING` tickets → **Cluster** themes → **Draft** KB/policy diff → **Generate** regression test → **Validate** safety/schema (`POST /api/improvements/{id}/validate`) → **Operator Approve & 1-Click Rollback**. | [analyzer.py](backend/analyzer.py), [Operator.tsx](frontend/src/components/Operator.tsx), [main.py](backend/main.py) |

---

## Documentation & Audit Reports

- **[Performance & Cost Report](docs/PERFORMANCE_AND_COST_REPORT.md):** Full Cost per Successfully Resolved Call math (`STT + LLM + TTS + LiveKit`), latency & caching optimizations, and benchmark tables.
- **[Comprehensive Engineering, Security & Voice AI Audit Report](docs/audit/AUDIT_REPORT.md):** Architecture DFD, OWASP Top 10 / API Security findings, database WAL/concurrency verification, and Voice AI guardrail evidence.
