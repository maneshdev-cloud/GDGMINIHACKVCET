import { useEffect, useState } from "react";
import { Check, Headphones, Lock, RotateCcw, ShieldCheck, Sparkles, Undo2, Unlock, Wrench } from "lucide-react";
import type { CallEventItem, OverviewResponse } from "../App.tsx";
import { Loader } from "./ui/loader.tsx";

interface OperatorProps {
  overview: OverviewResponse | null;
  connected?: boolean;
  events?: CallEventItem[];
  onRefresh: () => void;
  onJoinAsOperator: (url: string, token: string, roomName: string) => void;
  controlledTab?: "faults" | "handoff" | "improve";
  onTabChange?: (tab: "faults" | "handoff" | "improve") => void;
  unlocked?: boolean;
  onUnlockedChange?: (unlocked: boolean) => void;
}

const DEFAULT_DEMO_OPERATOR_KEY = "veridesk-op-demo";

function deriveOperatorPresence(
  connected: boolean,
  events: CallEventItem[],
  pendingCount: number,
): { color: string; shape: "sphere" | "ripple"; speed: number; label: string } {
  const maxTurnId = events.reduce((max, ev) => (ev.turn_id > max ? ev.turn_id : max), -1);
  const turnEvents = maxTurnId >= 0 ? events.filter((ev) => ev.turn_id === maxTurnId) : [];

  const isReconciled = turnEvents.some((ev) => {
    if (ev.event_type === "reconciled" && ev.payload?.db_verified === true) return true;
    if (ev.event_type === "tool_result") {
      const out = (ev.payload?.output ?? {}) as Record<string, unknown>;
      return out.db_verified === true;
    }
    return false;
  });

  const hasUnknown =
    !isReconciled &&
    turnEvents.some((ev) => {
      if (ev.event_type === "timeout_unknown") return true;
      if (ev.event_type === "state_change" && ev.payload?.state === "UNKNOWN") return true;
      if (ev.event_type === "tool_result") {
        const out = (ev.payload?.output ?? {}) as Record<string, unknown>;
        return out.error === "TIMEOUT_UNKNOWN";
      }
      return false;
    });

  if (hasUnknown || pendingCount > 0) {
    return {
      color: "#f59e0b",
      shape: "ripple",
      speed: 1.15,
      label: pendingCount > 0 ? `${pendingCount} handoff pending` : "Turn verification pending",
    };
  }
  if (connected) {
    return {
      color: "#10b981",
      shape: "sphere",
      speed: 1.0,
      label: "Live call connected",
    };
  }
  return {
    color: "#64748b",
    shape: "sphere",
    speed: 0.4,
    label: "Desk idle",
  };
}

export function Operator({
  overview,
  connected = false,
  events = [],
  onRefresh,
  onJoinAsOperator,
  controlledTab,
  onTabChange,
  unlocked: controlledUnlocked,
  onUnlockedChange,
}: OperatorProps) {
  const [localTab, setLocalTab] = useState<"faults" | "handoff" | "improve">("faults");
  const [busy, setBusy] = useState(false);
  const [localUnlocked, setLocalUnlocked] = useState(false);
  const [operatorKey, setOperatorKey] = useState(DEFAULT_DEMO_OPERATOR_KEY);
  const [opError, setOpError] = useState<string | null>(null);

  const tab = controlledTab ?? localTab;
  const setTab = (next: "faults" | "handoff" | "improve") => {
    setLocalTab(next);
    onTabChange?.(next);
  };

  const unlocked = controlledUnlocked ?? localUnlocked;
  const setUnlocked = (next: boolean) => {
    setLocalUnlocked(next);
    onUnlockedChange?.(next);
  };

  useEffect(() => {
    if (controlledTab) setLocalTab(controlledTab);
  }, [controlledTab]);

  const chaos = overview?.chaos ?? {
    force_slot_race: false,
    force_timeout_after_commit: false,
    operator_offline: false,
  };

  const opFetch = async (url: string, body?: unknown) => {
    setOpError(null);
    const res = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Operator-Key": operatorKey.trim(),
      },
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    if (!res.ok) {
      const errData = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }));
      setOpError(errData.detail || `Operator action failed (${res.status})`);
      if (res.status === 401) {
        setUnlocked(false);
      }
      return null;
    }
    return res.json();
  };

  const toggleChaos = async (patch: Partial<typeof chaos>) => {
    if (!unlocked) return;
    setBusy(true);
    try {
      await opFetch("/api/chaos", { ...chaos, ...patch });
      onRefresh();
    } finally {
      setBusy(false);
    }
  };

  const resetDb = async () => {
    if (!unlocked) return;
    setBusy(true);
    try {
      await opFetch("/api/demo/reset");
      onRefresh();
    } finally {
      setBusy(false);
    }
  };

  const acceptHandoff = async (ticketId: string) => {
    if (!unlocked) return;
    setBusy(true);
    try {
      const data = await opFetch(`/api/handoff/${ticketId}/accept`);
      if (data && data.operator_token && data.url && data.room_name) {
        onJoinAsOperator(data.url, data.operator_token, data.room_name);
      }
      onRefresh();
    } finally {
      setBusy(false);
    }
  };

  const runAnalyzer = async () => {
    if (!unlocked) return;
    setBusy(true);
    try {
      await opFetch("/api/improvements/analyze");
      onRefresh();
    } finally {
      setBusy(false);
    }
  };

  const handleProposal = async (id: string, action: "validate" | "approve" | "rollback") => {
    if (!unlocked) return;
    setBusy(true);
    try {
      await opFetch(`/api/improvements/${id}/${action}`);
      onRefresh();
    } finally {
      setBusy(false);
    }
  };

  const pendingHandoffs = (overview?.handoff_tickets ?? []).filter((t) => t.status === "PENDING");
  const presence = deriveOperatorPresence(connected, events, pendingHandoffs.length);

  return (
    <section className="panel-surface" aria-labelledby="operator-heading">
      <div className="panel-header">
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <Loader
            size="sm"
            shape={presence.shape}
            color={presence.color}
            speed={presence.speed}
            variant="blur"
            aria-label={presence.label}
          />
          <div>
            <h2 id="operator-heading" className="panel-title">
              <Wrench size={16} color="#2dd4bf" aria-hidden="true" /> Operator Console
            </h2>
            <div style={{ fontSize: 12, color: "var(--ink-muted)", marginTop: 2 }}>{presence.label}</div>
          </div>
        </div>

        <div className="segmented-tabs" role="tablist" aria-label="Operator sections">
          <button
            type="button"
            role="tab"
            aria-selected={tab === "faults"}
            className={`tab-btn ${tab === "faults" ? "active" : ""}`}
            onClick={() => setTab("faults")}
          >
            Faults
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "handoff"}
            className={`tab-btn ${tab === "handoff" ? "active" : ""}`}
            onClick={() => setTab("handoff")}
          >
            Handoff {pendingHandoffs.length > 0 ? `(${pendingHandoffs.length})` : ""}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "improve"}
            className={`tab-btn ${tab === "improve" ? "active" : ""}`}
            onClick={() => setTab("improve")}
          >
            Improve
          </button>
        </div>
      </div>

      {/* Operator Key Bar */}
      <div className="toggle-row" style={{ flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <span className={`pill ${unlocked ? "green" : "amber"}`}>
            {unlocked ? <Unlock size={12} aria-hidden="true" /> : <Lock size={12} aria-hidden="true" />}
            {unlocked ? "Operator Unlocked" : "Operator Locked"}
          </span>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flex: "1 1 220px", justifyContent: "flex-end", flexWrap: "wrap", minWidth: 0 }}>
          <input
            type="password"
            className="input"
            style={{ flex: "1 1 130px", maxWidth: 195, padding: "8px 10px" }}
            aria-label="Operator key"
            value={operatorKey}
            onChange={(e) => setOperatorKey(e.target.value)}
            disabled={unlocked}
          />
          <button
            type="button"
            className={`btn ${unlocked ? "" : "primary"}`}
            style={{ minHeight: 44, flexShrink: 0 }}
            onClick={() => {
              setOpError(null);
              setUnlocked(!unlocked);
            }}
            aria-label={unlocked ? "Lock operator controls" : "Unlock operator controls"}
          >
            {unlocked ? "Lock" : "Unlock Operator"}
          </button>
        </div>
      </div>

      {opError && (
        <div
          className="event-item"
          role="alert"
          style={{
            borderColor: "rgba(248, 113, 113, 0.5)",
            background: "rgba(127, 29, 29, 0.38)",
            color: "#fecaca",
          }}
        >
          {opError}
        </div>
      )}

      {tab === "faults" && (
        <div className="operator-faults-grid" role="tabpanel" aria-label="Failure recovery tests">
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            <div style={{ fontSize: 12.5, color: "var(--ink-muted)", lineHeight: 1.45 }}>
              {unlocked
                ? "Arm deterministic chaos faults to test race-condition recovery and idempotent reconciliation live:"
                : "Unlock operator controls above to manage chaos switches or reset synthetic clinic data."}
            </div>

            <div className="toggle-row">
              <div>
                <strong>Simulate Taken Slot (Next Booking)</strong>
                <div style={{ fontSize: 12, color: "var(--ink-secondary)", marginTop: 2 }}>
                  Marks the requested slot taken before commit; VeriDesk surfaces 3 open alternatives.
                </div>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={chaos.force_slot_race}
                aria-label="Simulate Taken Slot"
                className={`btn ${chaos.force_slot_race ? "danger" : ""}`}
                disabled={busy || !unlocked}
                onClick={() => toggleChaos({ force_slot_race: !chaos.force_slot_race })}
              >
                {chaos.force_slot_race ? "Armed" : "Arm"}
              </button>
            </div>

            <div className="toggle-row">
              <div>
                <strong>Simulate Delayed Reply After Save</strong>
                <div style={{ fontSize: 12, color: "var(--ink-secondary)", marginTop: 2 }}>
                  Commits atomically in SQLite then returns <code>TIMEOUT_UNKNOWN</code>; VeriDesk reconciles cleanly.
                </div>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={chaos.force_timeout_after_commit}
                aria-label="Simulate Delayed Reply After Save"
                className={`btn ${chaos.force_timeout_after_commit ? "danger" : ""}`}
                disabled={busy || !unlocked}
                onClick={() => toggleChaos({ force_timeout_after_commit: !chaos.force_timeout_after_commit })}
              >
                {chaos.force_timeout_after_commit ? "Armed" : "Arm"}
              </button>
            </div>

            <div className="toggle-row">
              <div>
                <strong>Desk Operator Offline</strong>
                <div style={{ fontSize: 12, color: "var(--ink-secondary)", marginTop: 2 }}>
                  Forces escalations to create an honest callback ticket rather than promising live pickup.
                </div>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={chaos.operator_offline}
                aria-label="Desk Operator Offline"
                className={`btn ${chaos.operator_offline ? "danger" : ""}`}
                disabled={busy || !unlocked}
                onClick={() => toggleChaos({ operator_offline: !chaos.operator_offline })}
              >
                {chaos.operator_offline ? "Offline" : "Online"}
              </button>
            </div>

            <button
              type="button"
              className="btn subtle"
              onClick={resetDb}
              disabled={busy || !unlocked}
              style={{ marginTop: 4, alignSelf: "flex-start" }}
            >
              <RotateCcw size={14} aria-hidden="true" /> Reset Demo Clinic Records
            </button>
          </div>

          <aside
            style={{
              padding: 18,
              borderRadius: 12,
              border: "1px solid var(--line-hairline)",
              background: "var(--surface-800)",
              display: "flex",
              flexDirection: "column",
              gap: 14,
              alignSelf: "start",
            }}
            aria-label="Verification and recovery protocol"
          >
            <div style={{ fontSize: 13.5, fontWeight: 650, color: "var(--ink-primary)" }}>
              Verification &amp; Recovery Protocol
            </div>

            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <div style={{ padding: "11px 12px", borderRadius: 9, background: "rgba(255,255,255,0.025)", border: "1px solid var(--line-subtle)" }}>
                <div className="mono" style={{ fontSize: 11.5, color: "#fbbf24", fontWeight: 600 }}>SLOT_TAKEN</div>
                <div style={{ fontSize: 12.5, color: "var(--ink-secondary)", marginTop: 3, lineHeight: 1.45 }}>
                  Aborts the conflicting insert cleanly and returns the next 3 open slots for caller confirmation.
                </div>
              </div>

              <div style={{ padding: "11px 12px", borderRadius: 9, background: "rgba(255,255,255,0.025)", border: "1px solid var(--line-subtle)" }}>
                <div className="mono" style={{ fontSize: 11.5, color: "#38bdf8", fontWeight: 600 }}>TIMEOUT_UNKNOWN</div>
                <div style={{ fontSize: 12.5, color: "var(--ink-secondary)", marginTop: 3, lineHeight: 1.45 }}>
                  Holds spoken confirmation until <code>get_operation_status</code> verifies the idempotency key in SQLite.
                </div>
              </div>

              <div style={{ padding: "11px 12px", borderRadius: 9, background: "rgba(255,255,255,0.025)", border: "1px solid var(--line-subtle)" }}>
                <div className="mono" style={{ fontSize: 11.5, color: "#2dd4bf", fontWeight: 600 }}>CALLBACK_TICKET</div>
                <div style={{ fontSize: 12.5, color: "var(--ink-secondary)", marginTop: 3, lineHeight: 1.45 }}>
                  When no desk coordinator is live, logs a callback ticket with full call summary instead of a dead transfer.
                </div>
              </div>
            </div>
          </aside>
        </div>
      )}

      {tab === "handoff" && (
        <div className="scroll-box" role="tabpanel" aria-label="Human handoff console">
          {(overview?.handoff_tickets ?? []).length === 0 ? (
            <div className="event-item" style={{ color: "var(--ink-muted)" }}>
              <Headphones size={14} style={{ verticalAlign: "middle", marginRight: 6 }} aria-hidden="true" />
              Escalated calls with structured caller context appear here.
            </div>
          ) : (
            (overview?.handoff_tickets ?? []).map((t) => (
              <div key={t.id} className="event-item">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                  <strong>
                    <span className="mono">{t.id}</span> · {t.summary?.patient_name ?? "Unverified Caller"}
                  </strong>
                  <span
                    className={`pill ${
                      t.status === "RESOLVED" || t.status === "ACCEPTED" ? "green" : "amber"
                    }`}
                  >
                    {t.status}
                  </span>
                </div>
                <div style={{ fontSize: 12.5, marginTop: 4, color: "var(--ink-secondary)" }}>
                  <strong>Intent:</strong> {t.intent} · <strong>Reason:</strong> {t.reason}
                </div>
                {t.summary?.summary_points && t.summary.summary_points.length > 0 && (
                  <ul style={{ margin: "6px 0", paddingLeft: 16, fontSize: 12, color: "var(--ink-secondary)" }}>
                    {t.summary.summary_points.map((pt, i) => (
                      <li key={i}>{pt}</li>
                    ))}
                  </ul>
                )}
                {t.status === "PENDING" && (
                  <button
                    type="button"
                    className="btn success"
                    disabled={busy || !unlocked}
                    onClick={() => acceptHandoff(t.id)}
                  >
                    <Headphones size={13} aria-hidden="true" /> Accept &amp; Join Voice Call
                  </button>
                )}
              </div>
            ))
          )}
        </div>
      )}

      {tab === "improve" && (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }} role="tabpanel" aria-label="Improvement suggestions">
          <button
            type="button"
            className="btn primary"
            disabled={busy || !unlocked}
            onClick={runAnalyzer}
            style={{ alignSelf: "flex-start" }}
          >
            <Sparkles size={14} aria-hidden="true" /> Find Gaps &amp; Draft Fixes
          </button>

          <div className="scroll-box">
            {(overview?.proposals ?? []).length === 0 ? (
              <div className="event-item" style={{ color: "var(--ink-muted)" }}>
                Ask an unanswered clinic question or escalate a call, then click above to draft a reviewed KB improvement.
              </div>
            ) : (
              (overview?.proposals ?? []).map((p) => (
                <div key={p.id} className="event-item">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                    <strong>
                      <span className="mono">{p.id}</span> · {p.cluster_theme}
                    </strong>
                    <span
                      className={`pill ${
                        p.status === "APPROVED" ? "green" : p.status === "ROLLED_BACK" ? "red" : "amber"
                      }`}
                    >
                      {p.status}
                    </span>
                  </div>
                  <div style={{ fontSize: 12, color: "var(--ink-secondary)", marginTop: 4 }}>
                    Topic: <code>{p.target_id}</code> · Eval Score:{" "}
                    <strong className="mono">{(p.baseline_score * 100).toFixed(0)}%</strong> →{" "}
                    <strong className="mono" style={{ color: "var(--mint-300)" }}>{(p.candidate_score * 100).toFixed(0)}%</strong>
                    {p.validation && (
                      <span
                        className={`pill ${p.validation.valid ? "green" : "red"}`}
                        style={{ marginLeft: 8, fontSize: 10.5 }}
                      >
                        {p.validation.valid ? `Validated (${p.validation.checks.length} checks)` : "Validation failed"}
                      </span>
                    )}
                  </div>
                  {Boolean(p.generated_test?.scenario) && (
                    <div
                      style={{
                        marginTop: 6,
                        padding: "6px 9px",
                        borderRadius: 6,
                        background: "rgba(15, 23, 42, 0.55)",
                        border: "1px solid var(--line-subtle)",
                        fontSize: 11.5,
                        color: "var(--ink-muted)",
                      }}
                    >
                      <strong style={{ color: "var(--ink-secondary)" }}>
                        Regression Test ({String(p.generated_test.id ?? "REG")}):
                      </strong>{" "}
                      {String(p.generated_test.scenario)}
                    </div>
                  )}
                  <pre
                    style={{
                      margin: "8px 0",
                      whiteSpace: "pre-wrap",
                      color: "#bbf7d0",
                      background: "rgba(6, 78, 59, 0.20)",
                      border: "1px solid rgba(52, 211, 153, 0.25)",
                      padding: 10,
                      borderRadius: 8,
                    }}
                  >
                    + {p.proposed_diff.after}
                  </pre>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                    {p.status === "DRAFT" && (
                      <>
                        <button
                          type="button"
                          className="btn ghost"
                          disabled={busy || !unlocked}
                          onClick={() => handleProposal(p.id, "validate")}
                        >
                          <ShieldCheck size={13} aria-hidden="true" /> Validate Draft
                        </button>
                        <button
                          type="button"
                          className="btn success"
                          disabled={busy || !unlocked || p.validation?.valid === false}
                          onClick={() => handleProposal(p.id, "approve")}
                        >
                          <Check size={13} aria-hidden="true" /> Approve &amp; Apply
                        </button>
                      </>
                    )}
                    {p.status === "APPROVED" && (
                      <button
                        type="button"
                        className="btn danger"
                        disabled={busy || !unlocked}
                        onClick={() => handleProposal(p.id, "rollback")}
                      >
                        <Undo2 size={13} aria-hidden="true" /> Revert Change
                      </button>
                    )}
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      )}
    </section>
  );
}
