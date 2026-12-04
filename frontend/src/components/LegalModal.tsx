import { useEffect } from "react";
import { AlertTriangle, FileText, Lock, ShieldCheck, X } from "lucide-react";

export type LegalTab = "terms" | "privacy";

interface LegalModalProps {
  activeTab: LegalTab | null;
  onTabChange: (tab: LegalTab) => void;
  onClose: () => void;
}

export function LegalModal({ activeTab, onTabChange, onClose }: LegalModalProps) {
  useEffect(() => {
    if (!activeTab) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [activeTab, onClose]);

  if (!activeTab) return null;

  return (
    <div className="legal-modal-backdrop" role="presentation" onClick={onClose}>
      <div
        className="legal-modal-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="legal-modal-title"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="panel-header" style={{ flexWrap: "nowrap" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
            {activeTab === "terms" ? (
              <FileText size={17} color="#2dd4bf" style={{ flexShrink: 0 }} aria-hidden="true" />
            ) : (
              <Lock size={17} color="#2dd4bf" style={{ flexShrink: 0 }} aria-hidden="true" />
            )}
            <h2 id="legal-modal-title" className="panel-title" style={{ fontSize: 15 }}>
              Apex Care Clinic &amp; VeriDesk AI — Legal Notice
            </h2>
          </div>

          <button
            type="button"
            className="btn subtle mobile-icon-btn"
            onClick={onClose}
            aria-label="Close legal dialog"
          >
            <X size={18} aria-hidden="true" />
          </button>
        </div>

        <div className="segmented-tabs" role="tablist" aria-label="Legal sections" style={{ alignSelf: "flex-start" }}>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "terms"}
            className={`tab-btn ${activeTab === "terms" ? "active" : ""}`}
            onClick={() => onTabChange("terms")}
          >
            Terms &amp; Conditions
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "privacy"}
            className={`tab-btn ${activeTab === "privacy" ? "active" : ""}`}
            onClick={() => onTabChange("privacy")}
          >
            Privacy Policy
          </button>
        </div>

        <div className="legal-modal-scroll">
          {activeTab === "terms" ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <div className="event-item">
                <strong style={{ display: "flex", alignItems: "center", gap: 6, color: "#5eead4" }}>
                  <ShieldCheck size={15} aria-hidden="true" /> 1. What VeriDesk Can Do
                </strong>
                <p style={{ margin: "6px 0 0", color: "var(--muted)" }}>
                  VeriDesk is an automated front-desk voice assistant for Apex Care Clinic. It answers approved clinic
                  questions (consultation timings, doctor fees, test preparation rules, and cancellation policies) from
                  the clinic knowledge base, checks real-time slot availability, and executes verified bookings,
                  reschedules, and cancellations.
                </p>
              </div>

              <div
                className="event-item"
                style={{ borderColor: "rgba(251, 191, 36, 0.45)", background: "rgba(120, 53, 15, 0.22)" }}
              >
                <strong style={{ display: "flex", alignItems: "center", gap: 6, color: "#fde68a" }}>
                  <AlertTriangle size={15} aria-hidden="true" /> 2. Medical &amp; Emergency Disclaimer
                </strong>
                <p style={{ margin: "6px 0 0", color: "var(--text)" }}>
                  VeriDesk is an <strong>administrative scheduling assistant only</strong>. It does{" "}
                  <strong>not</strong> provide medical diagnoses, symptom evaluations, prescriptions, dosage guidance,
                  or emergency triage. If you are experiencing severe pain, breathing difficulty, or any medical
                  emergency, hang up immediately and dial your local emergency helpline or visit the nearest hospital
                  emergency room.
                </p>
              </div>

              <div className="event-item">
                <strong style={{ display: "flex", alignItems: "center", gap: 6, color: "#7dd3fc" }}>
                  3. What Can Go Wrong &amp; System Safeguards
                </strong>
                <p style={{ margin: "6px 0 0", color: "var(--muted)" }}>
                  Automated speech recognition and live voice networks can encounter background noise, accent/language
                  ambiguity, or unexpected latency/timeouts. To prevent errors:
                </p>
                <ul style={{ margin: "6px 0 0", paddingLeft: 18, color: "var(--muted)", lineHeight: 1.5 }}>
                  <li>
                    <strong>Proof-Before-Promise Gate:</strong> VeriDesk never confirms a booking, reschedule, or
                    cancellation unless the clinic database returns a verified receipt (<code>db_verified</code>) in that exact
                    turn.
                  </li>
                  <li>
                    <strong>Explicit Confirmation:</strong> Changes to appointments require clear caller confirmation
                    after reading back doctor, date, and time.
                  </li>
                  <li>
                    <strong>Timeout &amp; Handoff Recovery:</strong> Delayed database writes are checked via idempotency
                    keys without duplicate bookings, and human desk handoff or callback tickets are available whenever
                    needed.
                  </li>
                </ul>
              </div>
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <div className="event-item">
                <strong style={{ display: "flex", alignItems: "center", gap: 6, color: "#5eead4" }}>
                  <Lock size={15} aria-hidden="true" /> 1. Identity &amp; PIN Protection
                </strong>
                <p style={{ margin: "6px 0 0", color: "var(--muted)" }}>
                  Caller 4-digit PINs are salted and hashed at rest using PBKDF2-SHA256. Identity verification is bound
                  strictly server-side to your active call session token, blocking any attempt to read or modify another
                  patient&apos;s appointments.
                </p>
              </div>

              <div className="event-item">
                <strong style={{ display: "flex", alignItems: "center", gap: 6, color: "#7dd3fc" }}>
                  2. Call Telemetry &amp; Synthetic Demo Records
                </strong>
                <p style={{ margin: "6px 0 0", color: "var(--muted)" }}>
                  Live speech transcripts, tool execution steps, and latency/cost telemetry are stored locally in the
                  clinic SQLite audit ledger during a call so the Status panel and operator handoff summary stay
                  verifiably accurate. All pre-seeded profiles (<code>PAT-101</code>, <code>PAT-102</code>, <code>PAT-103</code>) are synthetic test
                  records created for demonstration; do not submit real sensitive personal health data in demo mode.
                </p>
              </div>

              <div className="event-item">
                <strong style={{ display: "flex", alignItems: "center", gap: 6, color: "#fde68a" }}>
                  3. Operator Access Control &amp; Traffic Limits
                </strong>
                <p style={{ margin: "6px 0 0", color: "var(--muted)" }}>
                  Mutating operator endpoints (fault testing, handoff acceptance, knowledge-base updates, and demo
                  resets) require the server-side <code>X-Operator-Key</code> and are protected by per-IP rate limiting and request
                  size limits.
                </p>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
