import { Activity, CheckCircle2, ShieldAlert, FileCheck2, Clock } from "lucide-react";
import type { CallEventItem, OverviewResponse, SessionDetail } from "../App.tsx";

interface LedgerProps {
  sessionDetail: SessionDetail | null;
  events: CallEventItem[];
  overview: OverviewResponse | null;
  clientLatencies: number[];
}

function percentile(values: number[], p: number): number | null {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const idx = Math.min(sorted.length - 1, Math.ceil((p / 100) * sorted.length) - 1);
  return Math.round(sorted[idx]);
}

function stateBadgeClass(state: string): string {
  if (state === "DB_VERIFIED" || state === "VERIFIED") return "green";
  if (state === "UNKNOWN" || state === "SLOT_TAKEN") return "amber";
  if (state === "FORBIDDEN_OTHER_PATIENT" || state === "AUTH_REQUIRED") return "red";
  return "blue";
}

export function Ledger({ sessionDetail, events, overview, clientLatencies }: LedgerProps) {
  const stateEvents = events.filter((e) => e.event_type === "state_change");
  const currentState = stateEvents.length
    ? String(stateEvents[stateEvents.length - 1].payload.state ?? "IDLE")
    : "IDLE";

  const clientP95 = percentile(clientLatencies, 95);
  const metrics = overview?.metrics;
  const p95Display = clientP95 ?? metrics?.p95_latency_ms;
  const costPerResolved = metrics?.cost_per_resolved_call_usd;

  const proofEvents = events.filter((e) => e.event_type !== "transcript");

  return (
    <section className="card" aria-labelledby="ledger-heading">
      <div className="card-header">
        <h2 id="ledger-heading" className="card-title">
          <Activity size={16} color="#7dd3fc" aria-hidden="true" /> Verified Action Ledger & Telemetry
        </h2>
        <span className={`pill ${stateBadgeClass(currentState)}`} aria-live="polite">
          State: {currentState}
        </span>
      </div>

      {/* Headline Metrics */}
      <div className="metrics-grid">
        <div className="metric-box">
          <div className="metric-label">Cost / Resolved Call (Headline)</div>
          <div className="metric-value" style={{ color: "var(--green)" }}>
            {costPerResolved !== null && costPerResolved !== undefined ? `$${costPerResolved.toFixed(5)}` : "—"}
          </div>
          <div style={{ fontSize: 11.5, color: "var(--muted)" }}>
            {metrics?.resolved_calls ?? 0}/{metrics?.total_calls ?? 0} calls resolved
          </div>
        </div>

        <div className="metric-box">
          <div className="metric-label">P95 Turn Latency (Target ≤ 2000ms)</div>
          <div
            className="metric-value"
            style={{
              color:
                p95Display !== null && p95Display !== undefined && p95Display <= 2000
                  ? "var(--green)"
                  : "var(--amber)",
            }}
          >
            {p95Display !== null && p95Display !== undefined ? `${p95Display} ms` : "—"}
          </div>
          <div style={{ fontSize: 11.5, color: "var(--muted)" }}>
            {clientLatencies.length > 0 ? `Client audio n=${clientLatencies.length}` : "Backend pipeline P95"}
          </div>
        </div>

        <div className="metric-box">
          <div className="metric-label">False Confirmations (Target 0)</div>
          <div
            className="metric-value"
            style={{ color: (metrics?.false_confirmations ?? 0) === 0 ? "var(--green)" : "var(--red)" }}
          >
            {metrics?.false_confirmations ?? 0}
          </div>
        </div>

        <div className="metric-box">
          <div className="metric-label">Session Variable Usage</div>
          <div className="metric-value" style={{ fontSize: 13.5, lineHeight: 1.4 }}>
            {sessionDetail
              ? `${sessionDetail.session.llm_input_tokens + sessionDetail.session.llm_output_tokens} tok · ${sessionDetail.session.tts_chars} ch`
              : "No active call"}
          </div>
          {sessionDetail && (
            <div style={{ fontSize: 11.5, color: "var(--muted)" }}>
              STT: {sessionDetail.session.stt_seconds.toFixed(1)}s · ${sessionDetail.session.total_cost_usd.toFixed(5)}
            </div>
          )}
        </div>
      </div>

      {/* Event Timeline */}
      <div style={{ fontSize: 12, fontWeight: 600, color: "var(--muted)" }}>
        MCP, DB Verification Gate & Latency Trace
      </div>
      <div
        className="scroll-box"
        style={{ maxHeight: 210 }}
        role="log"
        aria-live="polite"
        aria-label="Real-time verification and tool ledger"
      >
        {proofEvents.length === 0 ? (
          <div className="event-item" style={{ color: "var(--muted)" }}>
            Tool calls, KB source citations, and DB verification receipts appear here in real time.
          </div>
        ) : (
          proofEvents
            .slice()
            .reverse()
            .map((ev) => {
              const isAlert =
                ev.event_type === "security_denied" ||
                ev.event_type === "slot_conflict" ||
                ev.event_type === "timeout_unknown" ||
                (ev.event_type === "verification_gate" && ev.payload.allowed === false);
              const isVerified = ev.event_type === "db_verified" || ev.event_type === "reconciled";
              return (
                <div
                  key={ev.id}
                  className="event-item"
                  style={{
                    borderColor: isVerified ? "#86efac" : isAlert ? "#fcd34d" : "var(--border)",
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <strong style={{ display: "flex", alignItems: "center", gap: 5 }}>
                      {isVerified ? (
                        <CheckCircle2 size={13} color="#86efac" aria-hidden="true" />
                      ) : isAlert ? (
                        <ShieldAlert size={13} color="#fcd34d" aria-hidden="true" />
                      ) : ev.event_type === "latency" ? (
                        <Clock size={13} color="#7dd3fc" aria-hidden="true" />
                      ) : (
                        <FileCheck2 size={13} color="#b6c4d8" aria-hidden="true" />
                      )}
                      {ev.event_type}
                    </strong>
                    <span style={{ fontSize: 11.5, color: "var(--muted)" }}>{ev.ts_iso.slice(11, 19)}</span>
                  </div>
                  <pre style={{ margin: "4px 0 0", whiteSpace: "pre-wrap", color: "#e2e8f0" }}>
                    {JSON.stringify(ev.payload)}
                  </pre>
                </div>
              );
            })
        )}
      </div>

      {/* Live SQLite Appointments */}
      <div style={{ fontSize: 12, fontWeight: 600, color: "var(--muted)" }}>
        SQLite WAL Ground Truth (Active Bookings)
      </div>
      <div className="scroll-box" style={{ maxHeight: 145 }} aria-label="SQLite bookings snapshot">
        {(overview?.appointments ?? []).map((apt) => (
          <div key={apt.id} className="event-item" style={{ padding: "7px 10px" }}>
            <div style={{ display: "flex", justifyContent: "space-between", gap: 6 }}>
              <strong>
                {apt.id} · {apt.patient_name ?? apt.patient_id}
              </strong>
              <span className={`pill ${apt.status === "BOOKED" ? "green" : "red"}`}>{apt.status}</span>
            </div>
            <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 2 }}>
              {apt.doctor_name} ({apt.service_type}) · {apt.date_label} {apt.time_label}
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
