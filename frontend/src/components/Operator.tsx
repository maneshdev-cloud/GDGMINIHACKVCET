import { useState } from "react";
import { Wrench, Headphones, Sparkles, RotateCcw, Check, Undo2, Lock, Unlock } from "lucide-react";
import type { OverviewResponse } from "../App.tsx";

interface OperatorProps {
  overview: OverviewResponse | null;
  onRefresh: () => void;
  onJoinAsOperator: (url: string, token: string, roomName: string) => void;
}

const DEFAULT_DEMO_OPERATOR_KEY = "veridesk-op-demo";

export function Operator({ overview, onRefresh, onJoinAsOperator }: OperatorProps) {
  const [tab, setTab] = useState<"chaos" | "handoff" | "improve">("chaos");
  const [busy, setBusy] = useState(false);
  const [unlocked, setUnlocked] = useState(false);
  const [operatorKey, setOperatorKey] = useState(DEFAULT_DEMO_OPERATOR_KEY);
  const [opError, setOpError] = useState<string | null>(null);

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

  const handleProposal = async (id: string, action: "approve" | "rollback") => {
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

  return (
    <section className="card" aria-labelledby="operator-heading">
      <div className="card-header">
        <h2 id="operator-heading" className="card-title">
          <Wrench size={16} color="#fcd34d" aria-hidden="true" /> Operator & Reliability Controls
        </h2>
        <div className="tabs" role="tablist" aria-label="Operator control sections">
          <button
            type="button"
            role="tab"
            aria-selected={tab === "chaos"}
            className={`tab-btn ${tab === "chaos" ? "active" : ""}`}
            onClick={() => setTab("chaos")}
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

      {/* 1-Click Operator Auth Lock Bar */}
      <div className="toggle-row" style={{ flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <span className={`pill ${unlocked ? "green" : "amber"}`}>
            {unlocked ? <Unlock size={11} aria-hidden="true" /> : <Lock size={11} aria-hidden="true" />}
            {unlocked ? "Operator Unlocked" : "Operator Locked"}
          </span>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 6, flex: 1, justifyContent: "flex-end" }}>
          <input
            type="password"
            className="input"
            style={{ width: 140, padding: "4px 8px", fontSize: 12 }}
            aria-label="Operator header key"
            value={operatorKey}
            onChange={(e) => setOperatorKey(e.target.value)}
            disabled={unlocked}
          />
          <button
            type="button"
            className={`btn ${unlocked ? "" : "primary"}`}
            style={{ padding: "5px 10px", fontSize: 12 }}
            onClick={() => {
              setOpError(null);
              setUnlocked((prev) => !prev);
            }}
            aria-label={unlocked ? "Lock operator controls" : "Unlock operator controls"}
          >
            {unlocked ? "Lock" : "Unlock Operator"}
          </button>
        </div>
      </div>

      {opError && (
        <div className="event-item" role="alert" style={{ borderColor: "#fca5a5", color: "#fecaca" }}>
          {opError}
        </div>
      )}

      {tab === "chaos" && (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }} role="tabpanel" aria-label="Fault injection controls">
          <div style={{ fontSize: 12.5, color: "var(--muted)" }}>
            {unlocked
              ? "Arm deterministic failure scenarios for live verification & judge demos:"
              : "Click Unlock Operator above (demo key pre-filled) to toggle chaos or reset controls."}
          </div>

          <div className="toggle-row">
            <div>
              <strong>Simulate Slot Race (Next Write)</strong>
              <div style={{ fontSize: 11.5, color: "var(--muted)" }}>
                One-shot: slot becomes booked mid-commit; agent must offer 3 alternatives.
              </div>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={chaos.force_slot_race}
              aria-label="Simulate Slot Race"
              className={`btn ${chaos.force_slot_race ? "danger" : ""}`}
              disabled={busy || !unlocked}
              onClick={() => toggleChaos({ force_slot_race: !chaos.force_slot_race })}
            >
              {chaos.force_slot_race ? "Armed" : "Arm"}
            </button>
          </div>

          <div className="toggle-row">
            <div>
              <strong>Simulate API Timeout After Commit</strong>
              <div style={{ fontSize: 11.5, color: "var(--muted)" }}>
                One-shot: DB commits, API times out into UNKNOWN; agent reconciles via idempotency key.
              </div>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={chaos.force_timeout_after_commit}
              aria-label="Simulate API Timeout After Commit"
              className={`btn ${chaos.force_timeout_after_commit ? "danger" : ""}`}
              disabled={busy || !unlocked}
              onClick={() => toggleChaos({ force_timeout_after_commit: !chaos.force_timeout_after_commit })}
            >
              {chaos.force_timeout_after_commit ? "Armed" : "Arm"}
            </button>
          </div>

          <div className="toggle-row">
            <div>
              <strong>Operator Desk Offline</strong>
              <div style={{ fontSize: 11.5, color: "var(--muted)" }}>
                Sticky: escalations fall back cleanly to CALLBACK_TICKET instead of live transfer.
              </div>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={chaos.operator_offline}
              aria-label="Operator Desk Offline"
              className={`btn ${chaos.operator_offline ? "danger" : ""}`}
              disabled={busy || !unlocked}
              onClick={() => toggleChaos({ operator_offline: !chaos.operator_offline })}
            >
              {chaos.operator_offline ? "Offline" : "Online"}
            </button>
          </div>

          <button
            type="button"
            className="btn"
            onClick={resetDb}
            disabled={busy || !unlocked}
            style={{ marginTop: 8 }}
          >
            <RotateCcw size={14} aria-hidden="true" /> Reset Synthetic Clinic Database
          </button>
        </div>
      )}

      {tab === "handoff" && (
        <div className="scroll-box" role="tabpanel" aria-label="Human handoff console">
          {(overview?.handoff_tickets ?? []).length === 0 ? (
            <div className="event-item" style={{ color: "var(--muted)" }}>
              <Headphones size={14} style={{ verticalAlign: "middle", marginRight: 6 }} aria-hidden="true" />
              Escalations with caller verification status & structured context summary will appear here.
            </div>
          ) : (
            (overview?.handoff_tickets ?? []).map((t) => (
              <div key={t.id} className="event-item">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                  <strong>
                    {t.id} · {t.summary?.patient_name ?? "Unverified Caller"}
                  </strong>
                  <span
                    className={`pill ${
                      t.status === "ACCEPTED" ? "green" : t.status === "PENDING" ? "amber" : "blue"
                    }`}
                  >
                    {t.status}
                  </span>
                </div>
                <div style={{ fontSize: 12, marginTop: 4, color: "#e2e8f0" }}>
                  <strong>Intent:</strong> {t.intent} · <strong>Reason:</strong> {t.reason}
                </div>
                {t.summary?.summary_points && t.summary.summary_points.length > 0 && (
                  <ul style={{ margin: "6px 0", paddingLeft: 16, fontSize: 11.5, color: "var(--muted)" }}>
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
                    <Headphones size={13} aria-hidden="true" /> Accept & Join WebRTC Call
                  </button>
                )}
              </div>
            ))
          )}
        </div>
      )}

      {tab === "improve" && (
        <div style={{ display: "flex", flexDirection: "column", gap: 10, flex: 1 }} role="tabpanel" aria-label="Self improvement proposals">
          <button
            type="button"
            className="btn primary"
            disabled={busy || !unlocked}
            onClick={runAnalyzer}
          >
            <Sparkles size={14} aria-hidden="true" /> Cluster Failures & Draft Proposals
          </button>

          <div className="scroll-box">
            {(overview?.proposals ?? []).length === 0 ? (
              <div className="event-item" style={{ color: "var(--muted)" }}>
                Ask an out-of-KB question or escalate a call, then click above to generate an operator-gated KB or policy fix + regression test.
              </div>
            ) : (
              (overview?.proposals ?? []).map((p) => (
                <div key={p.id} className="event-item">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                    <strong>
                      {p.id} · {p.cluster_theme}
                    </strong>
                    <span
                      className={`pill ${
                        p.status === "APPROVED" ? "green" : p.status === "ROLLED_BACK" ? "red" : "amber"
                      }`}
                    >
                      {p.status}
                    </span>
                  </div>
                  <div style={{ fontSize: 11.5, color: "var(--muted)", marginTop: 4 }}>
                    Target: <code>{p.target_id}</code> · Sandbox Score:{" "}
                    <strong>{(p.baseline_score * 100).toFixed(0)}%</strong> →{" "}
                    <strong style={{ color: "var(--green)" }}>{(p.candidate_score * 100).toFixed(0)}%</strong>
                  </div>
                  <pre style={{ margin: "6px 0", whiteSpace: "pre-wrap", color: "#e2e8f0" }}>
                    + {p.proposed_diff.after}
                  </pre>
                  <div style={{ display: "flex", gap: 8 }}>
                    {p.status === "DRAFT" && (
                      <button
                        type="button"
                        className="btn success"
                        disabled={busy || !unlocked}
                        onClick={() => handleProposal(p.id, "approve")}
                      >
                        <Check size={13} aria-hidden="true" /> Approve & Promote
                      </button>
                    )}
                    {p.status === "APPROVED" && (
                      <button
                        type="button"
                        className="btn danger"
                        disabled={busy || !unlocked}
                        onClick={() => handleProposal(p.id, "rollback")}
                      >
                        <Undo2 size={13} aria-hidden="true" /> Rollback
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
