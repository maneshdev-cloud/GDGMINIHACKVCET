# VeriDesk — Performance & Cost Report

**Domain:** Apex Care Clinic, Vasai (`maneshdev-cloud/GDGMINIHACKVCET`)  
**Headline Metric:** **Cost per Successfully Resolved Call** (`cost_per_resolved_call_usd`)

---

## 1. Headline Unit Economics Formula

VeriDesk measures variable unit cost end-to-end across all four runtime layers (`agent/worker.py :: _estimate_cost_breakdown`, `backend/main.py :: /api/overview`) and exposes it alongside **Task Completion Rate** (`task_completion_rate_pct`) in `MetricsPanel.tsx`:

$$\text{Cost per Successfully Resolved Call} = \frac{\sum_{\text{all sessions}} \left(\text{Cost}_{\text{STT}} + \text{Cost}_{\text{LLM (cached + uncached)}} + \text{Cost}_{\text{TTS}} + \text{Cost}_{\text{LiveKit WebRTC}}\right)}{\text{Count of Resolved Calls}}$$

Where `Count of Resolved Calls` equals sessions achieving a verified SQLite outcome (`BOOKED`, `RESCHEDULED`, `CANCELLED`, grounded KB answer, or logged `PENDING` handoff/callback ticket). Failed or abandoned calls are still summed in the numerator, preventing artificial inflation of efficiency.

---

## 2. Modeled Variable Cost Breakdown (`RATE_CARD`)

Prices encoded in `agent/worker.py :: RATE_CARD` (reference FX `₹85 / USD`):

| Component | Deepgram + Gemini Stack | Sarvam Unified + Gemini Stack |
|---|---|---|
| **STT** | Deepgram `nova-3`: `$0.0077 / min` | Sarvam `saaras`: `$0.0058 / min` (~`₹0.49/min`) |
| **LLM (Input)** | Gemini `2.5-flash-lite`: `$0.075 / 1M` (`$0.01875 / 1M` cached) | Gemini `2.5-flash-lite`: `$0.075 / 1M` (`$0.01875 / 1M` cached) |
| **LLM (Output)** | Gemini `2.5-flash-lite`: `$0.30 / 1M` | Gemini `2.5-flash-lite`: `$0.30 / 1M` (Groq / Sarvam Tier-2 fallback) |
| **TTS** | Deepgram `aura-2`: `$0.030 / 1k chars` | Sarvam `bulbul`: `$0.0238 / 1k chars` (~`₹2.00/1k chars`) |
| **WebRTC Media** | LiveKit Cloud: `$0.0005 / participant-min` (`2` participants) | LiveKit Cloud: `$0.0005 / participant-min` (`2` participants) |

### Typical 2.5-Minute Resolved Booking Call Comparison
Assumptions: `150s` room transport (`2` participants), `60s` caller speech (`1.0` min STT), `600` spoken assistant characters, `3,000` LLM input tokens (`2,200` cached prefix + `800` uncached), and `350` output tokens.

| Cost Category | Hackathon Free-Tier Mode | Production Scale (Sarvam + Gemini) | Production Scale (Deepgram + Gemini) |
|---|---|---|---|
| **Speech-to-Text (STT)** | `₹0` (Free trial / `$200` credit) | `$0.005800` | `$0.007700` |
| **Text-to-Speech (TTS)** | `₹0` (Free trial / `$200` credit) | `$0.014280` | `$0.018000` |
| **LLM Reasoning (Cached + Out)** | `₹0` (Google AI Studio free tier) | `$0.000206` (`~73%` input cached) | `$0.000206` (`~73%` input cached) |
| **LiveKit WebRTC Transport** | `₹0` (`5,000` free participant-min/mo) | `$0.002500` (post-free overage) | `$0.002500` (post-free overage) |
| **Total Cost / Resolved Call** | **`$0.00` (`₹0`)** | **`$0.022786` (`~₹1.94`)** | **`$0.028406` (`~₹2.41`)** |

*Note: Offline CI/testing consumes `external_tokens_used = 0` (`evals/test_backend.py`, `evals/test_10_scenarios.py`, `evals/test_500_queries.py`, `evals/mock_frontend_test.py`, `promptfooconfig.yaml`).*

---

## 3. Architecture & Cost / Latency Optimizations

1. **Prewarmed Silero VAD & Local Turn Detection (`agent/worker.py`, `agent/providers.py`):**
   Silero VAD loads once per worker process inside `server.setup_fnc = prewarm`, eliminating per-call model load penalties and cutting empty silence streaming before speech onset.
2. **Prompt-Cache Prefix Anchoring & Context Pruning (`agent/concierge.py :: prune_chat_context`):**
   `BASE_INSTRUCTIONS` stays byte-identical at index `0` across turns (`gemini_cached_per_1m = $0.01875` vs `$0.075` uncached — `4x` input token discount) while older bulky JSON tool payloads are compacted beyond `8` recent items and dynamic phase state travels concisely at the tail.
3. **Sarvam Unified Multilingual Speech & 3-Tier Circuit Breaker (`agent/fallbacks.py`):**
   Single-speaker Sarvam Saaras + Bulbul handles mid-utterance English ↔ Hindi ↔ Hinglish ↔ Marathi code-switching without switching voices or incurring duplicate synthesis setup, backed by a 60-second `ProviderCircuitBreaker` (`Gemini -> Groq -> Safe Mode`, `Sarvam -> Deepgram`).
4. **Preemptive LLM with `preemptive_tts=False` + Proof-Before-Promise Gate (`agent/concierge.py`):**
   Speculative response generation trims perceived TTFT without risking unverified audio playback: `enforce_response_gate` checks SQLite verification (`turn_db_verified`) at sentence boundaries before releasing a single TTS frame.
5. **SQLite WAL + Composite Indexes (`backend/db.py`):**
   `PRAGMA journal_mode=WAL`, `cache_size=-8000`, `temp_store=MEMORY`, `BEGIN IMMEDIATE`, and partial unique indexes (`uq_active_slot_booking`) sustain sub-millisecond reads and thread-safe atomic commits without external Redis/Postgres network hops in edge deployments.

---

## 4. Performance Targets vs. Observed Local & Simulated Results

| Metric | Rubric Target | Observed Offline / Simulated Result | Live Mic Telemetry Status |
|---|---|---|---|
| **500-Query Stress Suite Pass Rate** (`evals/stress_500_report.json`) | `100%` reliability | **`500 / 500` (`100.0%`, `0` failures)** | Deterministic SQLite/KB verified |
| **Out-of-KB Hallucination Rate** (`evals/stress_500_report.json`) | `<= 2%` | **`0.0%` (`0 / 40` OOV false matches)** | Enforced by `KB + enforce_response_gate` |
| **False Booking Confirmations** (`evals/stress_500_report.json` + API) | `0` | **`0` across all `500` queries & mock E2E** | Enforced per-turn in `ClinicConcierge` |
| **Local KB Lookup Latency** (`5_kb_and_abstention`, `100` queries) | `< 50 ms` | **`avg 2.122 ms · p50 1.514 ms · p95 4.532 ms`** | N/A (local FTS5 + OOV gate) |
| **Overall 500-Query Wall / Per-Query** (`evals/stress_500_report.json`) | Low DB overhead | **`avg 23.45 ms · p50 26.49 ms · p95 45.85 ms`** | N/A (offline SQLite + FastAPI) |
| **Simulated Turn P50 / P95 Latency** (`evals/mock_frontend_test.py`) | `<= 2000 ms` SLO | **`145.0 ms` P50 / `180.0 ms` P95 (simulated baseline)** | Ready to populate after live mic test |
| **End-to-End Voice Turn Latency** (`STT + EOU + LLM TTFT + MCP + TTS`) | `< 2000 ms` P95 | *Streamed live to `MetricsPanel.tsx` per turn* | **Ready to populate after live mic test** |
| **Live Cost / Resolved Call USD** (`agent/worker.py` `usage`) | `<= $0.05` / call | **`$0.00` (zero-token evals) / `$0.023–$0.028` modeled** | **Ready to populate after live mic test** |

### Live Mic Population Procedure
When running a live microphone call with BYOK keys enabled (`RUN_LIVE_EVALS=1` or active `agent.worker`), `agent/worker.py` automatically captures real WebRTC `latency` stage waterfalls (`stt_ms`, `eou_ms`, `llm_ttft_ms`, `mcp_db_ms`, `tts_ttfb_ms`, `turn_ms`) and posts `cost_breakdown` (`stt_cost_usd`, `tts_cost_usd`, `llm_cost_usd`, `livekit_cost_usd`) to `/api/internal/session/{token}/usage`, updating `Metrics & Cost` live in the dashboard.
