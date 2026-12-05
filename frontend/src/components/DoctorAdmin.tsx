import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  Calendar,
  CheckCircle2,
  ClipboardList,
  Eye,
  EyeOff,
  Lock,
  LogOut,
  RefreshCw,
  Save,
  ShieldCheck,
  Stethoscope,
  UserCheck,
} from "lucide-react";
import type { DoctorProfileItem } from "../App.tsx";

export interface DoctorBookingItem {
  id: string;
  patient_id: string;
  patient_name: string;
  patient_phone: string;
  service_type: string;
  slot_id: string;
  date_label: string;
  time_label: string;
  start_iso: string;
  status: string;
  notes: string;
  created_at: string;
  updated_at: string;
}

export interface CallbackTicketItem {
  ticket_id: string;
  session_token: string;
  patient_id: string | null;
  patient_phone: string;
  patient_name: string;
  doctor_id: string;
  reason: string;
  status: "PENDING" | "RESOLVED";
  source: "WAITLIST" | "LLM_FALLBACK" | "ESCALATION";
  resolved_by: string | null;
  resolved_at: string | null;
  created_at: string;
}

export interface DoctorSlotItem {
  slot_id: string;
  service_type: string;
  start_iso: string;
  date_label: string;
  time_label: string;
  status: "OPEN" | "BOOKED" | "BLOCKED";
}

interface DoctorDashboardData {
  doctor: DoctorProfileItem;
  bookings: DoctorBookingItem[];
  callback_tickets: CallbackTicketItem[];
  slots: DoctorSlotItem[];
}

interface DoctorAdminProps {
  doctors: DoctorProfileItem[];
  authToken: string | null;
  authDoctor: DoctorProfileItem | null;
  onAuthSuccess: (token: string, doctor: DoctorProfileItem) => void;
  onAuthClear: () => void;
  onOverviewRefresh: () => void;
}

type AdminTab = "bookings" | "tickets" | "profile";

export function DoctorAdmin({
  doctors,
  authToken,
  authDoctor,
  onAuthSuccess,
  onAuthClear,
  onOverviewRefresh,
}: DoctorAdminProps) {
  const [selectedDoctorId, setSelectedDoctorId] = useState<string>(() => doctors[0]?.id || "DOC-MEHTA");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [loginBusy, setLoginBusy] = useState(false);
  const [loginError, setLoginError] = useState<string | null>(null);

  const [tab, setTab] = useState<AdminTab>("bookings");
  const [ticketFilter, setTicketFilter] = useState<"ALL" | "PENDING" | "RESOLVED">("ALL");
  const [dashboard, setDashboard] = useState<DoctorDashboardData | null>(null);
  const [loadingDash, setLoadingDash] = useState(false);
  const [dashError, setDashError] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const [busyTicketId, setBusyTicketId] = useState<string | null>(null);

  // Editable Profile & Schedule state
  const [qual, setQual] = useState("");
  const [licNumber, setLicNumber] = useState("");
  const [licExpiry, setLicExpiry] = useState("");
  const [feeInr, setFeeInr] = useState("500");
  const [bioShort, setBioShort] = useState("");
  const [slotDrafts, setSlotDrafts] = useState<Record<string, "OPEN" | "BLOCKED">>({});
  const [savingProfile, setSavingProfile] = useState(false);
  const hydratedAuthKeyRef = useRef<string | null>(null);

  useEffect(() => {
    if (!doctors.some((d) => d.id === selectedDoctorId) && doctors[0]?.id) {
      setSelectedDoctorId(doctors[0].id);
    }
  }, [doctors, selectedDoctorId]);

  const loadDashboard = useCallback(async (forceHydrateForm = false) => {
    if (!authToken) return;
    setLoadingDash(true);
    setDashError(null);
    try {
      const res = await fetch(`/api/admin/doctor/dashboard?ticket_status=${ticketFilter}`, {
        headers: { "X-Doctor-Token": authToken },
      });
      if (res.status === 401 || res.status === 403) {
        onAuthClear();
        setLoginError("Your doctor session expired. Please sign in again.");
        return;
      }
      const data = await res.json();
      if (!res.ok) {
        setDashError(data.detail || "Unable to load doctor dashboard.");
        return;
      }
      setDashboard(data);
      const doc = data.doctor as DoctorProfileItem;
      const authKey = `${authToken}:${doc.id}`;
      if (forceHydrateForm || hydratedAuthKeyRef.current !== authKey) {
        hydratedAuthKeyRef.current = authKey;
        setQual(doc.qualification ?? "");
        setLicNumber(doc.license_number ?? "");
        setLicExpiry(doc.license_valid_until ?? "2029-12-31");
        setFeeInr(String(doc.fee_inr ?? 500));
        setBioShort(doc.bio_short ?? "");
        setSlotDrafts({});
      }
    } catch {
      setDashError("Could not reach the clinic backend to refresh your doctor dashboard.");
    } finally {
      setLoadingDash(false);
    }
  }, [authToken, ticketFilter, onAuthClear]);

  useEffect(() => {
    if (authToken) {
      void loadDashboard();
    } else {
      hydratedAuthKeyRef.current = null;
      setDashboard(null);
    }
  }, [authToken, loadDashboard]);

  const handleLogin = async (e: FormEvent) => {
    e.preventDefault();
    if (loginBusy) return;
    setLoginError(null);
    if (!password.trim()) {
      setLoginError("Please enter your doctor admin password.");
      return;
    }
    setLoginBusy(true);
    try {
      const res = await fetch("/api/admin/doctor/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          doctor_id: selectedDoctorId,
          password: password,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setLoginError(data.detail || "Invalid doctor ID or password.");
        return;
      }
      setPassword("");
      setActionMsg(null);
      onAuthSuccess(data.token, data.doctor as DoctorProfileItem);
    } catch {
      setLoginError("Network error while reaching the clinic authentication service.");
    } finally {
      setLoginBusy(false);
    }
  };

  const handleLogout = async () => {
    if (authToken) {
      try {
        await fetch("/api/admin/doctor/logout", {
          method: "POST",
          headers: { "X-Doctor-Token": authToken },
        });
      } catch {
        // Ignore network issues while clearing client session
      }
    }
    setDashboard(null);
    setActionMsg(null);
    onAuthClear();
  };

  const handleTicketStatus = async (ticketId: string, nextStatus: "PENDING" | "RESOLVED") => {
    if (!authToken) return;
    setBusyTicketId(ticketId);
    setDashError(null);
    setActionMsg(null);
    try {
      const res = await fetch(`/api/admin/doctor/tickets/${ticketId}`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          "X-Doctor-Token": authToken,
        },
        body: JSON.stringify({ status: nextStatus }),
      });
      if (res.status === 401) {
        onAuthClear();
        setLoginError("Session expired. Please sign in again.");
        return;
      }
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setDashError(data.detail || "Could not update ticket status.");
        return;
      }
      setActionMsg(`Ticket ${ticketId} marked as ${nextStatus}.`);
      await loadDashboard();
    } catch {
      setDashError("Failed to update callback ticket.");
    } finally {
      setBusyTicketId(null);
    }
  };

  const toggleSlotDraft = (slot: DoctorSlotItem) => {
    if (slot.status === "BOOKED") return;
    const current = slotDrafts[slot.slot_id] ?? (slot.status === "BLOCKED" ? "BLOCKED" : "OPEN");
    const next: "OPEN" | "BLOCKED" = current === "OPEN" ? "BLOCKED" : "OPEN";
    setSlotDrafts((prev) => ({ ...prev, [slot.slot_id]: next }));
  };

  const handleSaveProfile = async (e: FormEvent) => {
    e.preventDefault();
    if (!authToken || savingProfile) return;
    setSavingProfile(true);
    setDashError(null);
    setActionMsg(null);
    try {
      const slotUpdates = Object.entries(slotDrafts).map(([slot_id, status]) => ({ slot_id, status }));
      const parsedFee = Number(feeInr);
      const res = await fetch("/api/admin/doctor/profile", {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          "X-Doctor-Token": authToken,
        },
        body: JSON.stringify({
          qualification: qual.trim(),
          license_number: licNumber.trim(),
          license_valid_until: licExpiry.trim(),
          bio_short: bioShort.trim(),
          fee_inr: Number.isFinite(parsedFee) && parsedFee >= 0 ? Math.round(parsedFee) : undefined,
          slot_updates: slotUpdates,
        }),
      });
      if (res.status === 401) {
        onAuthClear();
        setLoginError("Session expired. Please sign in again.");
        return;
      }
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setDashError(data.detail || "Unable to save doctor profile.");
        return;
      }
      setActionMsg("Profile, license validity & schedule saved cleanly in SQLite.");
      await loadDashboard(true);
      onOverviewRefresh();
    } catch {
      setDashError("Could not save profile changes.");
    } finally {
      setSavingProfile(false);
    }
  };

  if (!authToken) {
    return (
      <section className="panel-surface" aria-labelledby="doctor-admin-login-heading" style={{ maxWidth: 560, margin: "0 auto", width: "100%" }}>
        <div className="panel-header">
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <span className="patient-avatar" aria-hidden="true">
              <Stethoscope size={18} />
            </span>
            <div>
              <h2 id="doctor-admin-login-heading" className="panel-title">
                Doctor Admin Panel
              </h2>
              <div style={{ fontSize: 12.5, color: "var(--ink-muted)", marginTop: 2 }}>
                Sign in with your clinic doctor credentials to manage bookings, callbacks &amp; license profile.
              </div>
            </div>
          </div>
          <span className="pill amber">
            <Lock size={12} aria-hidden="true" /> Protected
          </span>
        </div>

        <form onSubmit={(e) => void handleLogin(e)} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <input
            type="text"
            autoComplete="username"
            value={selectedDoctorId}
            readOnly
            tabIndex={-1}
            aria-hidden="true"
            style={{ position: "absolute", width: 1, height: 1, opacity: 0, pointerEvents: "none" }}
          />
          <div>
            <label htmlFor="doc-login-select" style={{ display: "block", fontSize: 12.5, fontWeight: 600, color: "var(--ink-secondary)", marginBottom: 6 }}>
              Select Doctor Profile
            </label>
            <select
              id="doc-login-select"
              className="input"
              value={selectedDoctorId}
              onChange={(e) => {
                setSelectedDoctorId(e.target.value);
                setLoginError(null);
              }}
            >
              {doctors.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name} ({d.id})
                </option>
              ))}
            </select>
          </div>

          <div>
            <label htmlFor="doc-login-password" style={{ display: "block", fontSize: 12.5, fontWeight: 600, color: "var(--ink-secondary)", marginBottom: 6 }}>
              Doctor Password
            </label>
            <div style={{ position: "relative", display: "flex", alignItems: "center" }}>
              <input
                id="doc-login-password"
                type={showPassword ? "text" : "password"}
                className="input"
                autoComplete="current-password"
                placeholder="Enter doctor admin password"
                value={password}
                onChange={(e) => {
                  setPassword(e.target.value);
                  setLoginError(null);
                }}
                style={{ paddingRight: 44 }}
              />
              <button
                type="button"
                className="btn subtle"
                onClick={() => setShowPassword((s) => !s)}
                aria-label={showPassword ? "Hide password" : "Show password"}
                style={{
                  position: "absolute",
                  right: 6,
                  minHeight: 32,
                  height: 32,
                  width: 32,
                  padding: 0,
                  borderRadius: 7,
                }}
              >
                {showPassword ? <EyeOff size={14} aria-hidden="true" /> : <Eye size={14} aria-hidden="true" />}
              </button>
            </div>
            <div style={{ fontSize: 11.5, color: "var(--ink-muted)", marginTop: 6 }}>
              Verified against PBKDF2-SHA256 digests with per-IP brute-force lockout protection. Demo credential is documented in <code>.env.example</code>.
            </div>
          </div>

          {loginError && (
            <div className="media-recovery-card red" style={{ margin: 0 }} role="alert">
              <span style={{ fontSize: 13, color: "#fecaca" }}>{loginError}</span>
            </div>
          )}

          <button type="submit" className="btn primary" disabled={loginBusy} style={{ minHeight: 44 }}>
            <Lock size={15} aria-hidden="true" />
            {loginBusy ? "Verifying…" : "Sign In to Doctor Admin"}
          </button>
        </form>
      </section>
    );
  }

  const docProfile = dashboard?.doctor ?? authDoctor;
  const bookings = dashboard?.bookings ?? [];
  const tickets = (dashboard?.callback_tickets ?? []).map((t) => ({
    ...t,
    status: (t.status === "RESOLVED" ? "RESOLVED" : "PENDING") as "PENDING" | "RESOLVED",
  }));
  const slots = dashboard?.slots ?? [];
  const pendingTicketCount = tickets.filter((t) => t.status === "PENDING").length;

  return (
    <section className="panel-surface" aria-labelledby="doctor-admin-heading">
      <div className="panel-header">
        <div style={{ display: "flex", alignItems: "center", gap: 12, minWidth: 0 }}>
          <span className="patient-avatar" aria-hidden="true">
            <UserCheck size={18} />
          </span>
          <div style={{ minWidth: 0 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <h2 id="doctor-admin-heading" className="panel-title">
                {docProfile?.name ?? "Doctor Workspace"}
              </h2>
              <span className="pill green">
                <ShieldCheck size={12} aria-hidden="true" /> Authenticated
              </span>
            </div>
            <div style={{ fontSize: 12.5, color: "var(--ink-muted)", marginTop: 3 }}>
              {docProfile?.qualification || docProfile?.specialty} · License {docProfile?.license_number} (Valid till{" "}
              {docProfile?.license_valid_until})
            </div>
          </div>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <div className="segmented-tabs" role="tablist" aria-label="Doctor admin tabs">
            <button
              type="button"
              role="tab"
              aria-selected={tab === "bookings"}
              className={`tab-btn ${tab === "bookings" ? "active" : ""}`}
              onClick={() => setTab("bookings")}
            >
              My Bookings ({bookings.length})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "tickets"}
              className={`tab-btn ${tab === "tickets" ? "active" : ""}`}
              onClick={() => setTab("tickets")}
            >
              Callback Tickets {pendingTicketCount > 0 ? `(${pendingTicketCount})` : ""}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "profile"}
              className={`tab-btn ${tab === "profile" ? "active" : ""}`}
              onClick={() => setTab("profile")}
            >
              My Profile &amp; License
            </button>
          </div>

          <button
            type="button"
            className="btn subtle"
            onClick={() => void loadDashboard()}
            disabled={loadingDash}
            aria-label="Refresh doctor dashboard"
            style={{ minHeight: 38 }}
          >
            <RefreshCw size={14} aria-hidden="true" />
          </button>

          <button
            type="button"
            className="btn danger"
            onClick={() => void handleLogout()}
            style={{ minHeight: 38 }}
          >
            <LogOut size={14} aria-hidden="true" /> Logout
          </button>
        </div>
      </div>

      {dashError && (
        <div className="media-recovery-card red" style={{ margin: 0 }} role="alert">
          <span style={{ fontSize: 13, color: "#fecaca" }}>{dashError}</span>
        </div>
      )}

      {actionMsg && (
        <div
          className="event-item"
          role="status"
          style={{
            borderColor: "rgba(52, 211, 153, 0.45)",
            background: "rgba(6, 78, 59, 0.3)",
            color: "#bbf7d0",
          }}
        >
          <CheckCircle2 size={14} style={{ verticalAlign: "middle", marginRight: 6 }} aria-hidden="true" />
          {actionMsg}
        </div>
      )}

      {tab === "bookings" && (
        <div className="scroll-box" role="tabpanel" aria-label="Doctor bookings">
          {bookings.length === 0 ? (
            <div className="event-item" style={{ color: "var(--ink-muted)" }}>
              <Calendar size={14} style={{ verticalAlign: "middle", marginRight: 6 }} aria-hidden="true" />
              No bookings recorded under your profile yet.
            </div>
          ) : (
            bookings.map((b) => (
              <div key={b.id} className="event-item" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <strong>
                    {b.patient_name}{" "}
                    <span className="mono" style={{ color: "var(--verdigris-400)", fontSize: 12 }}>
                      · {b.id}
                    </span>
                  </strong>
                  <span className={`pill ${b.status === "BOOKED" ? "green" : b.status === "CANCELLED" ? "red" : "blue"}`}>
                    {b.status}
                  </span>
                </div>
                <div className="tabular" style={{ fontSize: 12.5, color: "var(--ink-secondary)" }}>
                  {b.date_label} · {b.time_label} · {b.service_type}
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", gap: 10, fontSize: 12, color: "var(--ink-muted)", flexWrap: "wrap" }}>
                  <span className="mono">Phone: {b.patient_phone}</span>
                  {b.notes && <span>Note: {b.notes}</span>}
                </div>
              </div>
            ))
          )}
        </div>
      )}

      {tab === "tickets" && (
        <div style={{ display: "flex", flexDirection: "column", gap: 12 }} role="tabpanel" aria-label="Doctor callback tickets">
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
            <span style={{ fontSize: 12.5, color: "var(--ink-muted)" }}>
              Priority Waitlist, Escalation &amp; LLM Safe-Mode callback requests routed to your queue.
            </span>
            <div className="segmented-tabs">
              {(["ALL", "PENDING", "RESOLVED"] as const).map((f) => (
                <button
                  key={f}
                  type="button"
                  className={`tab-btn ${ticketFilter === f ? "active" : ""}`}
                  onClick={() => setTicketFilter(f)}
                >
                  {f}
                </button>
              ))}
            </div>
          </div>

          <div className="scroll-box">
            {tickets.length === 0 ? (
              <div className="event-item" style={{ color: "var(--ink-muted)" }}>
                <ClipboardList size={14} style={{ verticalAlign: "middle", marginRight: 6 }} aria-hidden="true" />
                No callback tickets match this filter.
              </div>
            ) : (
              tickets.map((t) => (
                <div key={t.ticket_id} className="event-item" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <strong className="mono" style={{ color: "var(--verdigris-400)" }}>
                        {t.ticket_id}
                      </strong>
                      <strong>{t.patient_name}</strong>
                      <span className="pill blue">{t.source}</span>
                    </div>
                    <span className={`pill ${t.status === "RESOLVED" ? "green" : "amber"}`}>{t.status}</span>
                  </div>

                  <div style={{ fontSize: 13, color: "var(--ink-secondary)" }}>{t.reason}</div>

                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
                    <span className="mono" style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>
                      Phone: {t.patient_phone} · {t.created_at}
                    </span>

                    {t.status === "PENDING" ? (
                      <button
                        type="button"
                        className="btn success"
                        style={{ minHeight: 36 }}
                        disabled={busyTicketId === t.ticket_id}
                        onClick={() => void handleTicketStatus(t.ticket_id, "RESOLVED")}
                      >
                        <CheckCircle2 size={14} aria-hidden="true" />
                        {busyTicketId === t.ticket_id ? "Updating…" : "Mark Resolved"}
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="btn subtle"
                        style={{ minHeight: 36 }}
                        disabled={busyTicketId === t.ticket_id}
                        onClick={() => void handleTicketStatus(t.ticket_id, "PENDING")}
                      >
                        Reopen
                      </button>
                    )}
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      )}

      {tab === "profile" && (
        <form onSubmit={(e) => void handleSaveProfile(e)} style={{ display: "flex", flexDirection: "column", gap: 16 }} role="tabpanel" aria-label="Doctor profile and schedule">
          <div className="doctor-admin-split">
            <div>
              <label htmlFor="doc-prof-qual" style={{ display: "block", fontSize: 12, fontWeight: 600, color: "var(--ink-secondary)", marginBottom: 6 }}>
                Qualification
              </label>
              <input
                id="doc-prof-qual"
                type="text"
                className="input"
                value={qual}
                onChange={(e) => setQual(e.target.value)}
                required
              />
            </div>

            <div>
              <label htmlFor="doc-prof-lic" style={{ display: "block", fontSize: 12, fontWeight: 600, color: "var(--ink-secondary)", marginBottom: 6 }}>
                Medical License Number
              </label>
              <input
                id="doc-prof-lic"
                type="text"
                className="input"
                value={licNumber}
                onChange={(e) => setLicNumber(e.target.value)}
                required
              />
            </div>

            <div>
              <label htmlFor="doc-prof-exp" style={{ display: "block", fontSize: 12, fontWeight: 600, color: "var(--ink-secondary)", marginBottom: 6 }}>
                License Valid Until (YYYY-MM-DD)
              </label>
              <input
                id="doc-prof-exp"
                type="date"
                className="input"
                value={licExpiry}
                onChange={(e) => setLicExpiry(e.target.value)}
                required
              />
            </div>

            <div>
              <label htmlFor="doc-prof-fee" style={{ display: "block", fontSize: 12, fontWeight: 600, color: "var(--ink-secondary)", marginBottom: 6 }}>
                Consultation Fee (INR)
              </label>
              <input
                id="doc-prof-fee"
                type="number"
                min={0}
                max={50000}
                className="input"
                value={feeInr}
                onChange={(e) => setFeeInr(e.target.value)}
              />
            </div>
          </div>

          <div>
            <label htmlFor="doc-prof-bio" style={{ display: "block", fontSize: 12, fontWeight: 600, color: "var(--ink-secondary)", marginBottom: 6 }}>
              Short Bio / Consultation Scope
            </label>
            <textarea
              id="doc-prof-bio"
              rows={2}
              className="input"
              style={{ minHeight: 68, resize: "vertical" }}
              value={bioShort}
              onChange={(e) => setBioShort(e.target.value)}
              required
            />
          </div>

          <div>
            <div style={{ fontSize: 12.5, fontWeight: 600, color: "var(--ink-secondary)", marginBottom: 8 }}>
              Upcoming Schedule Availability (tap unbooked slots to toggle Open / Blocked)
            </div>
            <div className="doctor-slot-chip-grid">
              {slots.slice(0, 12).map((s) => {
                const effStatus = slotDrafts[s.slot_id] ?? s.status;
                const isBooked = s.status === "BOOKED";
                return (
                  <button
                    key={s.slot_id}
                    type="button"
                    disabled={isBooked}
                    onClick={() => toggleSlotDraft(s)}
                    className={`doctor-slot-chip ${effStatus.toLowerCase()}`}
                    aria-label={`${s.date_label} ${s.time_label} (${effStatus})`}
                  >
                    <span className="tabular">
                      {s.date_label.split(",")[0]} · {s.time_label}
                    </span>
                    <span
                      className="mono"
                      style={{
                        fontSize: 10.5,
                        color: effStatus === "OPEN" ? "#6ee7b7" : effStatus === "BLOCKED" ? "#fde68a" : "#94a3b8",
                      }}
                    >
                      {effStatus}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>

          <button type="submit" className="btn primary" disabled={savingProfile} style={{ alignSelf: "flex-start", minHeight: 44 }}>
            <Save size={15} aria-hidden="true" />
            {savingProfile ? "Saving Changes…" : "Save Profile & Schedule"}
          </button>
        </form>
      )}
    </section>
  );
}
