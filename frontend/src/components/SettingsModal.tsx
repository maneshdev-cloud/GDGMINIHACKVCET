import { useEffect, useRef, useState } from "react";
import { CheckCircle2, KeyRound, Lock, ShieldCheck, X } from "lucide-react";

interface SettingsModalProps {
  open: boolean;
  sessionToken: string | null;
  callSecret?: string | null;
  verifiedPatientId: string | null;
  verifiedPatientName?: string | null;
  activePhoneHint?: string | null;
  onClose: () => void;
  onPinResetSuccess?: (patientId: string, patientName: string) => void;
}

export function SettingsModal({
  open,
  sessionToken,
  callSecret = null,
  verifiedPatientId,
  verifiedPatientName,
  activePhoneHint,
  onClose,
  onPinResetSuccess,
}: SettingsModalProps) {
  const [phone, setPhone] = useState(activePhoneHint ?? "");
  const [currentPin, setCurrentPin] = useState("");
  const [newPin, setNewPin] = useState("");
  const [confirmPin, setConfirmPin] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const onCloseRef = useRef(onClose);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    if (!open) return;
    if (activePhoneHint) setPhone(activePhoneHint);
    setCurrentPin("");
    setNewPin("");
    setConfirmPin("");
    setError(null);
    setSuccessMsg(null);
  }, [open, activePhoneHint]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onCloseRef.current();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open]);

  if (!open) return null;

  const isSessionVerified = Boolean(verifiedPatientId && sessionToken && callSecret);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSuccessMsg(null);

    const cleanNew = newPin.replace(/\D/g, "");
    const cleanConfirm = confirmPin.replace(/\D/g, "");
    if (cleanNew.length !== 4) {
      setError("New PIN must be exactly 4 digits.");
      return;
    }
    if (cleanNew !== cleanConfirm) {
      setError("New PIN entries do not match.");
      return;
    }

    const payload: Record<string, string> = { new_pin: cleanNew };
    if (isSessionVerified && sessionToken && verifiedPatientId && callSecret) {
      payload.session_token = sessionToken;
      payload.call_secret = callSecret;
      payload.patient_id = verifiedPatientId;
    } else {
      const cleanPhone = phone.replace(/\D/g, "").slice(-10);
      const cleanCurr = currentPin.replace(/\D/g, "");
      if (cleanPhone.length < 10) {
        setError("Enter your 10-digit registered phone number.");
        return;
      }
      if (cleanCurr.length !== 4) {
        setError("Enter your current 4-digit PIN (or verify on a voice call first).");
        return;
      }
      payload.phone = cleanPhone;
      payload.current_pin = cleanCurr;
    }

    setBusy(true);
    try {
      const res = await fetch("/api/patient/reset-pin", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data?.ok) {
        setError(String(data?.detail || data?.message || "Unable to update PIN right now."));
        return;
      }
      // Immediately clear sensitive PIN inputs so raw PINs never sit in UI state.
      setCurrentPin("");
      setNewPin("");
      setConfirmPin("");
      setSuccessMsg(
        String(data.message || "Your 4-digit PIN has been securely updated and re-hashed."),
      );
      if (data.patient_id && data.patient_name) {
        onPinResetSuccess?.(String(data.patient_id), String(data.patient_name));
      }
    } catch {
      setError("Network error while contacting the clinic server.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="legal-modal-backdrop" role="presentation" onClick={onClose}>
      <div
        className="legal-modal-dialog"
        style={{ maxWidth: 520 }}
        role="dialog"
        aria-modal="true"
        aria-labelledby="settings-modal-title"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="panel-header" style={{ flexWrap: "nowrap" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
            <KeyRound size={17} color="#2dd4bf" style={{ flexShrink: 0 }} aria-hidden="true" />
            <h2 id="settings-modal-title" className="panel-title" style={{ fontSize: 15 }}>
              Patient Security Settings
            </h2>
          </div>

          <button
            type="button"
            className="btn subtle mobile-icon-btn"
            onClick={onClose}
            aria-label="Close Settings"
          >
            <X size={17} aria-hidden="true" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="legal-modal-body" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <div className="legal-card" style={{ gap: 8 }}>
            <h3 style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <ShieldCheck size={14} color="#2dd4bf" aria-hidden="true" />
              {isSessionVerified ? "Active Verified Caller" : "Verify Account to Reset PIN"}
            </h3>
            <p style={{ fontSize: 12.5 }}>
              {isSessionVerified
                ? `Signed in on this session as ${verifiedPatientName ?? verifiedPatientId} (${verifiedPatientId}). Set your new secret 4-digit PIN below.`
                : "Enter your registered phone number and current 4-digit PIN below. Raw PINs are never saved in your browser."}
            </p>
          </div>

          {isSessionVerified && (
            <input
              type="text"
              readOnly
              value={verifiedPatientId ?? ""}
              autoComplete="username"
              tabIndex={-1}
              aria-hidden="true"
              style={{
                position: "absolute",
                width: 1,
                height: 1,
                overflow: "hidden",
                clipPath: "inset(50%)",
                whiteSpace: "nowrap",
              }}
            />
          )}

          {!isSessionVerified && (
            <>
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <label htmlFor="reset-phone" style={{ fontSize: 12.5, fontWeight: 600, color: "var(--ink-secondary)" }}>
                  Registered 10-Digit Phone Number
                </label>
                <input
                  id="reset-phone"
                  type="tel"
                  inputMode="numeric"
                  className="input mono"
                  placeholder="9820111222"
                  value={phone}
                  onChange={(e) => setPhone(e.target.value)}
                  autoComplete="tel"
                />
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <label htmlFor="reset-curr-pin" style={{ fontSize: 12.5, fontWeight: 600, color: "var(--ink-secondary)" }}>
                  Current 4-Digit PIN
                </label>
                <input
                  id="reset-curr-pin"
                  type="password"
                  inputMode="numeric"
                  maxLength={4}
                  className="input mono"
                  placeholder="••••"
                  value={currentPin}
                  onChange={(e) => setCurrentPin(e.target.value.replace(/\D/g, "").slice(0, 4))}
                  autoComplete="current-password"
                />
              </div>
            </>
          )}

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              <label htmlFor="reset-new-pin" style={{ fontSize: 12.5, fontWeight: 600, color: "var(--ink-secondary)" }}>
                New 4-Digit PIN
              </label>
              <input
                id="reset-new-pin"
                type="password"
                inputMode="numeric"
                maxLength={4}
                className="input mono"
                placeholder="4 digits"
                value={newPin}
                onChange={(e) => setNewPin(e.target.value.replace(/\D/g, "").slice(0, 4))}
                autoComplete="new-password"
              />
            </div>

            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              <label htmlFor="reset-confirm-pin" style={{ fontSize: 12.5, fontWeight: 600, color: "var(--ink-secondary)" }}>
                Confirm New PIN
              </label>
              <input
                id="reset-confirm-pin"
                type="password"
                inputMode="numeric"
                maxLength={4}
                className="input mono"
                placeholder="Repeat 4 digits"
                value={confirmPin}
                onChange={(e) => setConfirmPin(e.target.value.replace(/\D/g, "").slice(0, 4))}
                autoComplete="new-password"
              />
            </div>
          </div>

          {error && (
            <div
              role="alert"
              style={{
                padding: "10px 12px",
                borderRadius: 9,
                border: "1px solid rgba(248, 113, 113, 0.45)",
                background: "rgba(127, 29, 29, 0.35)",
                color: "#fecaca",
                fontSize: 12.5,
              }}
            >
              {error}
            </div>
          )}

          {successMsg && (
            <div
              role="status"
              style={{
                padding: "10px 12px",
                borderRadius: 9,
                border: "1px solid rgba(52, 211, 153, 0.45)",
                background: "rgba(6, 78, 59, 0.35)",
                color: "#6ee7b7",
                fontSize: 12.5,
                display: "flex",
                alignItems: "center",
                gap: 8,
              }}
            >
              <CheckCircle2 size={15} style={{ flexShrink: 0 }} aria-hidden="true" />
              <span>{successMsg}</span>
            </div>
          )}

          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 12,
              paddingTop: 6,
            }}
          >
            <span style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--ink-muted)" }}>
              <Lock size={12} aria-hidden="true" /> PBKDF2-SHA256 hashed in SQLite
            </span>
            <button type="submit" className="btn primary" disabled={busy} style={{ minHeight: 42 }}>
              {busy ? "Updating…" : "Reset PIN"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
