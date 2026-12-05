import { useRef } from "react";
import { useGSAP } from "@gsap/react";
import { gsap } from "gsap";
import { BarChart3, Clock, ShieldCheck } from "lucide-react";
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

const TARGET_TURN_MS = 2000;

export function MetricsPanel({ sessionDetail, events, overview, clientLatencies }: MetricsPanelProps) {
  const containerRef = useRef<HTMLElement>(null);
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
  const costEvents = events.filter((e) => e.event_type === "cost_breakdown");
  const latestCostEv = costEvents.length
    ? (costEvents[costEvents.length - 1].payload as Record<string, unknown>)
    : null;
  const liveCostNum =
    typeof latestCostEv?.total_cost_usd === "number"
      ? Math.max(sessionDetail?.session.total_cost_usd ?? 0, latestCostEv.total_cost_usd)
      : (sessionDetail?.session.total_cost_usd ?? null);
  const hasAnyCalls = (metrics?.total_calls ?? 0) > 0;
  const latestClientAudio = clientLatencies.length ? clientLatencies[clientLatencies.length - 1] : null;
  const formatMs = (v: number | null | undefined) => (v !== null && v !== undefined ? `${Math.round(v)} ms` : "—");

  const stages = [
    { key: "stt", label: "Speech-to-Text (STT)", value: latestTiming?.stt_ms, color: "#38bdf8" },
    { key: "eou", label: "End-of-Utterance (EOU)", value: latestTiming?.eou_ms, color: "#60a5fa" },
    { key: "llm", label: "LLM First Token (TTFT)", value: latestTiming?.llm_ttft_ms, color: "#2dd4bf" },
    { key: "db", label: "MCP + SQLite Commit", value: latestTiming?.mcp_db_ms, color: "#34d399" },
    { key: "tts", label: "Voice Synth (TTS TTFB)", value: latestTiming?.tts_ttfb_ms, color: "#a78bfa" },
  ];

  const turnTotal = latestClientAudio ?? latestTiming?.turn_ms ?? null;
  const maxStageScale = Math.max(
    TARGET_TURN_MS,
    turnTotal ?? 0,
    ...stages.map((s) => Number(s.value ?? 0)),
  );

  useGSAP(
    () => {
      const mm = gsap.matchMedia();
      mm.add("(prefers-reduced-motion: no-preference)", () => {
        gsap.fromTo(
          ".waterfall-fill",
          { scaleX: 0 },
          { scaleX: 1, duration: 0.45, stagger: 0.05, ease: "power2.out", transformOrigin: "left center" },
        );
      });
      return () => mm.revert();
    },
    { scope: containerRef, dependencies: [latestTiming, latestClientAudio] },
  );

  return (
    <section ref={containerRef} className="panel-surface" aria-labelledby="metrics-heading">
      <div className="panel-header">
        <div>
          <h2 id="metrics-heading" className="panel-title">
            <BarChart3 size={17} color="#2dd4bf" aria-hidden="true" /> Telemetry, Cost &amp; Latency
          </h2>
          <div style={{ fontSize: 12.5, color: "var(--ink-muted)", marginTop: 3 }}>
            Real-time call resolution unit economics and proof-gate integrity across SQLite telemetry.
          </div>
        </div>
        <span className="pill green">
          <ShieldCheck size={12} aria-hidden="true" /> Gate Violations: {metrics?.false_confirmations ?? 0}
        </span>
      </div>

      {/* Asymmetric Bento KPI Strip */}
      <div className="bento-kpis">
        <div className="kpi-tile">
          <span className="kpi-label">Cost / Resolved Call</span>
          <span className="kpi-number" style={{ color: "var(--mint-300)" }}>
            {costPerResolved !== null && costPerResolved !== undefined ? `$${costPerResolved.toFixed(5)}` : "—"}
          </span>
          <span className="kpi-foot tabular">
            {hasAnyCalls ? (
              <>
                {metrics?.resolved_calls ?? 0}/{metrics?.total_calls ?? 0} resolved
                {metrics?.task_completion_rate_pct !== null && metrics?.task_completion_rate_pct !== undefined
                  ? ` (${metrics.task_completion_rate_pct}%)`
                  : ""}{" "}
                · ${(metrics?.total_cost_usd ?? 0).toFixed(5)} total
              </>
            ) : (
              "No live calls recorded yet"
            )}
          </span>
        </div>

        <div className="kpi-tile">
          <span className="kpi-label">P95 Turn Latency</span>
          <span
            className="kpi-number"
            style={{
              color:
                p95Display === null || p95Display === undefined
                  ? "var(--ink-muted)"
                  : p95Display <= TARGET_TURN_MS
                    ? "var(--mint-300)"
                    : "var(--amber-400)",
            }}
          >
            {p95Display !== null && p95Display !== undefined ? `${Math.round(p95Display)} ms` : "—"}
          </span>
          <span className="kpi-foot tabular">
            P50: {p50Display !== null && p50Display !== undefined ? `${Math.round(p50Display)} ms` : "—"} · SLO &le; {TARGET_TURN_MS} ms
          </span>
        </div>

        <div className="kpi-tile">
          <span className="kpi-label">False Confirmations</span>
          <span
            className="kpi-number"
            style={{ color: (metrics?.false_confirmations ?? 0) === 0 ? "var(--mint-300)" : "var(--crimson-400)" }}
          >
            {metrics?.false_confirmations ?? 0}
          </span>
          <span className="kpi-foot tabular">
            Blocked unverified claims: {metrics?.blocked_unverified_claims ?? 0}
          </span>
        </div>

        <div className="kpi-tile">
          <span className="kpi-label">Active Session Usage</span>
          <span className="kpi-number" style={{ fontSize: 17, color: liveCostNum !== null ? "var(--ink-primary)" : "var(--ink-muted)" }}>
            {liveCostNum !== null ? `$${liveCostNum.toFixed(5)}` : "—"}
          </span>
          <span className="kpi-foot tabular">
            {sessionDetail
              ? `${sessionDetail.session.stt_seconds.toFixed(1)}s STT · ${sessionDetail.session.tts_chars} TTS chars · ${sessionDetail.session.llm_cached_tokens} cached`
              : "No active session"}
          </span>
        </div>
      </div>

      {/* Balanced Two-Column Telemetry Layout: Waterfall Left + Runtime Stack Right */}
      <div className="metrics-split-row">
        <div
          style={{
            padding: 18,
            borderRadius: 12,
            border: "1px solid var(--line-hairline)",
            background: "var(--surface-800)",
            display: "flex",
            flexDirection: "column",
            gap: 14,
          }}
          aria-label="Turn latency waterfall chart"
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13.5, fontWeight: 650, color: "var(--ink-primary)" }}>
              <Clock size={15} color="#38bdf8" aria-hidden="true" /> Turn Latency Breakdown
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 12 }}>
              <span className="pill cyan">SLO ≤ {TARGET_TURN_MS} ms</span>
              <span className="mono" style={{ color: "var(--ink-secondary)" }}>
                Turn Total: <strong style={{ color: "var(--ink-primary)" }}>{formatMs(turnTotal)}</strong>
              </span>
            </div>
          </div>

          <div style={{ display: "flex", flexDirection: "column", gap: 11 }}>
            {stages.map((st) => {
              const val = typeof st.value === "number" ? Math.max(0, st.value) : null;
              const pct = val !== null ? Math.min(100, Math.max(3, (val / maxStageScale) * 100)) : 0;
              return (
                <div key={st.key} className="waterfall-row">
                  <span className="waterfall-label">{st.label}</span>
                  <div className="waterfall-track">
                    {val !== null && (
                      <div
                        className="waterfall-fill"
                        style={{
                          width: `${pct}%`,
                          height: "100%",
                          borderRadius: 999,
                          background: st.color,
                        }}
                      />
                    )}
                  </div>
                  <span
                    className="mono waterfall-val"
                    style={{ color: val !== null ? "var(--ink-primary)" : "var(--ink-muted)" }}
                  >
                    {formatMs(val)}
                  </span>
                </div>
              );
            })}
          </div>

          {stages.every((st) => typeof st.value !== "number") && (
            <div
              style={{
                padding: "10px 12px",
                borderRadius: 8,
                border: "1px dashed var(--line-hairline)",
                fontSize: 12,
                color: "var(--ink-muted)",
                lineHeight: 1.5,
              }}
            >
              No per-stage voice breakdown logged yet in this session — live voice calls automatically stream STT, EOU, LLM TTFT, SQLite commit, and TTS stages.
            </div>
          )}
        </div>

        <div
          style={{
            padding: 18,
            borderRadius: 12,
            border: "1px solid var(--line-hairline)",
            background: "var(--surface-800)",
            display: "flex",
            flexDirection: "column",
            justifyContent: "space-between",
            gap: 14,
          }}
          aria-label="Runtime stack and verification guardrails"
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13.5, fontWeight: 650, color: "var(--ink-primary)" }}>
              <ShieldCheck size={15} color="#2dd4bf" aria-hidden="true" /> Runtime &amp; Session Details
            </div>
            <span className="mono" style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>
              Config {overview?.active_config_version ?? "—"}
            </span>
          </div>

          <div style={{ display: "flex", flexDirection: "column", gap: 9, fontSize: 12.5 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, paddingBottom: 8, borderBottom: "1px solid var(--line-subtle)" }}>
              <span style={{ color: "var(--ink-muted)" }}>Speech Pipeline (STT/TTS)</span>
              <span className="mono" style={{ color: "var(--ink-primary)", fontWeight: 600 }}>
                {overview?.providers.speech_provider ?? "—"}
              </span>
            </div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, paddingBottom: 8, borderBottom: "1px solid var(--line-subtle)" }}>
              <span style={{ color: "var(--ink-muted)" }}>Reasoning Model</span>
              <span className="mono" style={{ color: "var(--ink-primary)", fontWeight: 600 }}>
                {overview?.providers.llm_provider ?? "—"}
              </span>
            </div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, paddingBottom: 8, borderBottom: "1px solid var(--line-subtle)" }}>
              <span style={{ color: "var(--ink-muted)" }}>LiveKit Transport</span>
              <span
                className="mono"
                style={{
                  color: overview?.providers.livekit_configured ? "var(--mint-300)" : "var(--amber-400)",
                  fontWeight: 600,
                }}
              >
                {overview ? (overview.providers.livekit_configured ? "configured" : "dry-run only") : "—"}
              </span>
            </div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, paddingBottom: 8, borderBottom: "1px solid var(--line-subtle)" }}>
              <span style={{ color: "var(--ink-muted)" }}>Session Token Footprint</span>
              <span className="mono" style={{ color: "var(--ink-primary)" }}>
                {sessionDetail
                  ? `${sessionDetail.session.llm_input_tokens} in / ${sessionDetail.session.llm_output_tokens} out`
                  : "0 in / 0 out"}
              </span>
            </div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
              <span style={{ color: "var(--ink-muted)" }}>Cached Prompt Tokens</span>
              <span className="mono" style={{ color: "var(--mint-300)" }}>
                {latestTiming?.prompt_cached_tokens ?? sessionDetail?.session.llm_cached_tokens ?? 0}
              </span>
            </div>
          </div>

          <div
            style={{
              padding: "9px 12px",
              borderRadius: 8,
              background: "rgba(45, 212, 191, 0.06)",
              border: "1px solid rgba(45, 212, 191, 0.2)",
              fontSize: 12,
              color: "var(--ink-secondary)",
              lineHeight: 1.45,
            }}
          >
            {metrics?.cost_model ? `${metrics.cost_model} · ` : ""}Measured directly from SQLite session telemetry and Proof-Before-Promise verification logs.
          </div>
        </div>
      </div>
    </section>
  );
}
