import { BarChart3, Clock, DollarSign, ShieldCheck } from "lucide-react";
import type { CallEventItem, LatencyWaterfall, OverviewResponse, SessionDetail } from "../App.tsx";

interface MetricsPanelProps {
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

export function MetricsPanel({ sessionDetail, events, overview, clientLatencies }: MetricsPanelProps) {
  const metrics = overview?.metrics;
  const clientP50 = percentile(clientLatencies, 50);
  const clientP95 = percentile(clientLatencies, 95);
  const p95Display = metrics?.p95_latency_ms ?? clientP95;
  const p50Display = metrics?.p50_latency_ms ?? clientP50;
  const costPerResolved = metrics?.cost_per_resolved_call_usd;

  const latencyEvents = events.filter((e) => e.event_type === "latency");
  const latestTiming: LatencyWaterfall | null = latencyEvents.length
    ? (latencyEvents[latencyEvents.length - 1].payload as LatencyWaterfall)
    : (metrics?.latest_waterfall ?? null);
  const latestClientAudio = clientLatencies.length ? clientLatencies[clientLatencies.length - 1] : null;
  const formatMs = (v: number | null | undefined) => (v !== null && v !== undefined ? `${Math.round(v)} ms` : "—");

  return (
    <section className="card" aria-labelledby="metrics-heading">
      <div className="card-header">
        <h2 id="metrics-heading" className="card-title">
          <BarChart3 size={16} color="#2dd4bf" aria-hidden="true" /> Metrics & Cost
        </h2>
        <span className="pill green">
          <ShieldCheck size={12} aria-hidden="true" /> False confirmations: {metrics?.false_confirmations ?? 0}
        </span>
      </div>

      <div className="metrics-grid">
        <div className="metric-box">
          <div className="metric-label">Cost per Successfully Resolved Call</div>
          <div className="metric-value" style={{ color: "var(--green)", display: "flex", alignItems: "center", gap: 4 }}>
            <DollarSign size={16} aria-hidden="true" />
            {costPerResolved !== null && costPerResolved !== undefined ? costPerResolved.toFixed(5) : "—"}
          </div>
          <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 2 }}>
            Resolved calls: {metrics?.resolved_calls ?? 0} / {metrics?.total_calls ?? 0} (Total: $
            {(metrics?.total_cost_usd ?? 0).toFixed(4)})
          </div>
        </div>

        <div className="metric-box">
          <div className="metric-label">Turn Latency (P95 / P50)</div>
          <div
            className="metric-value"
            style={{
              color:
                p95Display !== null && p95Display !== undefined && p95Display <= 2000
                  ? "var(--green)"
                  : "var(--amber)",
            }}
          >
            {p95Display !== null && p95Display !== undefined ? `${Math.round(p95Display)} ms` : "—"}
            <span style={{ fontSize: 13, color: "var(--muted)", fontWeight: 500, marginLeft: 8 }}>
              (P50: {p50Display !== null && p50Display !== undefined ? `${Math.round(p50Display)} ms` : "—"})
            </span>
          </div>
          <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 2 }}>Target P95 under 2000 ms</div>
        </div>

        <div className="metric-box">
          <div className="metric-label">Zero False Confirmations Gate</div>
          <div
            className="metric-value"
            style={{ color: (metrics?.false_confirmations ?? 0) === 0 ? "var(--green)" : "var(--red)" }}
          >
            {metrics?.false_confirmations ?? 0}
          </div>
          <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 2 }}>
            All write claims gated on per-turn DB receipt
          </div>
        </div>

        <div className="metric-box">
          <div className="metric-label">Active Session Usage</div>
          <div className="metric-value" style={{ fontSize: 15, lineHeight: 1.4 }}>
            {sessionDetail
              ? `$${sessionDetail.session.total_cost_usd.toFixed(5)} · ${sessionDetail.session.tts_chars} TTS chars`
              : "No active session"}
          </div>
          {sessionDetail && (
            <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 2 }}>
              STT: {sessionDetail.session.stt_seconds.toFixed(1)}s · LLM in/out:{" "}
              {sessionDetail.session.llm_input_tokens}/{sessionDetail.session.llm_output_tokens} (cached:{" "}
              {sessionDetail.session.llm_cached_tokens})
            </div>
          )}
        </div>
      </div>

      <div className="event-item" style={{ padding: "12px" }} aria-label="Turn latency waterfall">
        <div style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5, fontWeight: 600, color: "var(--muted)" }}>
          <Clock size={14} color="#38bdf8" aria-hidden="true" /> Turn Latency Waterfall
        </div>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 8 }}>
          <span className="pill blue">STT: {formatMs(latestTiming?.stt_ms)}</span>
          <span className="pill blue">EOU: {formatMs(latestTiming?.eou_ms)}</span>
          <span className="pill blue">LLM TTFT: {formatMs(latestTiming?.llm_ttft_ms)}</span>
          <span className="pill green">MCP/DB: {formatMs(latestTiming?.mcp_db_ms)}</span>
          <span className="pill blue">TTS TTFB: {formatMs(latestTiming?.tts_ttfb_ms)}</span>
          <span className="pill">Turn Total: {formatMs(latestClientAudio ?? latestTiming?.turn_ms)}</span>
          {latestTiming?.prompt_cached_tokens !== undefined && latestTiming?.prompt_cached_tokens !== null && (
            <span className="pill green">Cached tokens: {latestTiming.prompt_cached_tokens}</span>
          )}
        </div>
      </div>
    </section>
  );
}
