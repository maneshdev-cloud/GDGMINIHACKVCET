import { useCallback, useEffect, useRef, useState, type CSSProperties, type MouseEvent } from "react";
import { LiveKitRoom, RoomAudioRenderer, StartAudio } from "@livekit/components-react";
import {
  AlertTriangle,
  ArrowLeft,
  BarChart3,
  Check,
  Copy,
  Headphones,
  Lock,
  Menu,
  Phone,
  ShieldCheck,
  Sparkles,
  Unlock,
  Users,
  X,
} from "lucide-react";
import { Caller, SYNTHETIC_CALLERS } from "./components/Caller.tsx";
import { Ledger } from "./components/Ledger.tsx";
import { MetricsPanel } from "./components/MetricsPanel.tsx";
import { Operator } from "./components/Operator.tsx";
import { ShaderBackground } from "./components/ui/poba-shade.tsx";
import { Loader } from "./components/ui/loader.tsx";
import {
  LiquidGlassExpandableSidebar,
  type GlassNavGroup,
  type GlassNavItem,
} from "./components/ui/liquid-glass-expandable-sidebar.tsx";

export interface CallEventItem {
  id: number;
  ts_iso: string;
  turn_id: number;
  event_type: string;
  payload: Record<string, unknown>;
}

export interface AppointmentItem {
  id: string;
  patient_id: string;
  patient_name?: string;
  doctor_name: string;
  service_type: string;
  slot_id: string;
  date_label: string;
  time_label: string;
  status: string;
}

export interface HandoffTicketItem {
  id: string;
  session_token: string;
  patient_id: string | null;
  patient_verified: number;
  intent: string;
  reason: string;
  summary: {
    patient_verified?: boolean;
    patient_name?: string;
    intent?: string;
    reason?: string;
    summary_points?: string[];
  };
  status: string;
  operator_name: string | null;
  created_at: string;
}

export interface ChaosState {
  force_slot_race: boolean;
  force_timeout_after_commit: boolean;
  operator_offline: boolean;
}

export interface LatencyWaterfall {
  turn_ms?: number | null;
  stt_ms?: number | null;
  eou_ms?: number | null;
  llm_ttft_ms?: number | null;
  mcp_db_ms?: number | null;
  tts_ttfb_ms?: number | null;
  prompt_cached_tokens?: number | null;
}

export interface OverviewMetrics {
  total_calls: number;
  resolved_calls: number;
  false_confirmations: number;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  latest_waterfall?: LatencyWaterfall | null;
  total_cost_usd: number;
  cost_per_resolved_call_usd: number | null;
}

export interface ProposalItem {
  id: string;
  created_at: string;
  cluster_theme: string;
  evidence_sessions: string[];
  target_type: string;
  target_id: string;
  proposed_diff: {
    action?: string;
    source_id?: string;
    title?: string;
    before?: string | null;
    after?: string;
  };
  generated_test: Record<string, unknown>;
  baseline_score: number;
  candidate_score: number;
  status: string;
}

export interface SessionDetail {
  session: {
    session_token: string;
    room_name: string;
    verified_patient_id: string | null;
    speech_provider: string;
    llm_provider: string;
    status: string;
    resolved: number;
    resolution_type: string;
    total_cost_usd: number;
    stt_seconds: number;
    tts_chars: number;
    llm_input_tokens: number;
    llm_cached_tokens: number;
    llm_output_tokens: number;
    p50_latency_ms: number | null;
    p95_latency_ms: number | null;
  };
  events: CallEventItem[];
}

export interface OverviewResponse {
  providers: {
    speech_provider: string;
    llm_provider: string;
    livekit_configured: boolean;
  };
  metrics: OverviewMetrics;
  chaos: ChaosState;
  appointments: AppointmentItem[];
  handoff_tickets: HandoffTicketItem[];
  proposals: ProposalItem[];
  active_config_version: string;
}

type SectionView = "call" | "metrics" | "patients" | "operator";

function getPresenceStatus(
  connected: boolean,
  events: CallEventItem[],
  pendingHandoffCount: number,
): { color: string; shape: "sphere" | "ripple"; speed: number; label: string; toneClass: string } {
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

  if (hasUnknown || pendingHandoffCount > 0) {
    return {
      color: "#f59e0b",
      shape: "ripple",
      speed: 1.15,
      label: pendingHandoffCount > 0 ? `${pendingHandoffCount} pending` : "Verifying",
      toneClass: "amber",
    };
  }
  if (connected) {
    return {
      color: "#10b981",
      shape: "sphere",
      speed: 1.0,
      label: "In Call",
      toneClass: "green",
    };
  }
  return {
    color: "#64748b",
    shape: "sphere",
    speed: 0.4,
    label: "Ready",
    toneClass: "",
  };
}

function getLiveVerifiedPatient(
  sessionDetail: SessionDetail | null,
  events: CallEventItem[],
): { id: string | null; name: string | null } {
  const fromSession = sessionDetail?.session.verified_patient_id ?? null;
  let id = fromSession;
  let name: string | null = null;

  for (const ev of events) {
    if (ev.event_type === "auth_verified") {
      if (typeof ev.payload?.patient_id === "string") id = ev.payload.patient_id;
      if (typeof ev.payload?.patient_name === "string") name = ev.payload.patient_name;
    } else if (ev.event_type === "tool_result" && ev.payload?.tool === "verify_caller") {
      const out = (ev.payload?.output ?? {}) as Record<string, unknown>;
      if (out.verified === true) {
        if (typeof out.patient_id === "string") id = out.patient_id;
        if (typeof out.patient_name === "string") name = out.patient_name;
      }
    }
  }

  if (id && !name) {
    const matched = SYNTHETIC_CALLERS.find((p) => p.id === id);
    if (matched) name = matched.name;
  }
  return { id, name };
}

export default function App() {
  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [sessionToken, setSessionToken] = useState<string | null>(null);
  const [sessionDetail, setSessionDetail] = useState<SessionDetail | null>(null);
  const [livekitConn, setLivekitConn] = useState<{ url: string; token: string; roomName: string } | null>(null);
  const [operatorConn, setOperatorConn] = useState<{ url: string; token: string; roomName: string } | null>(null);
  const [clientLatencies, setClientLatencies] = useState<number[]>([]);
  const [callError, setCallError] = useState<string | null>(null);
  const [liveEvents, setLiveEvents] = useState<CallEventItem[]>([]);
  const [agentVoiceState, setAgentVoiceState] = useState<string>("idle");

  const [activeNavId, setActiveNavId] = useState<string>("call");
  const [sectionView, setSectionView] = useState<SectionView>("call");
  const [operatorTab, setOperatorTab] = useState<"faults" | "handoff" | "improve">("faults");
  const [operatorUnlocked, setOperatorUnlocked] = useState(false);
  const [copiedPatientId, setCopiedPatientId] = useState<string | null>(null);
  const [mobileDrawerOpen, setMobileDrawerOpen] = useState(false);
  const menuBtnRef = useRef<HTMLButtonElement>(null);

  const fetchOverview = useCallback(async () => {
    try {
      const res = await fetch("/api/overview");
      if (res.ok) {
        const data: OverviewResponse = await res.json();
        setOverview(data);
      }
    } catch {
      // Backend may be starting up
    }
  }, []);

  const fetchSession = useCallback(async () => {
    if (!sessionToken) return;
    try {
      const res = await fetch(`/api/session/${sessionToken}`);
      if (res.ok) {
        const data: SessionDetail = await res.json();
        setSessionDetail(data);
      }
    } catch {
      // ignore transient errors
    }
  }, [sessionToken]);

  useEffect(() => {
    fetchOverview();
    const timer = setInterval(() => {
      fetchOverview();
      fetchSession();
    }, 1500);
    return () => clearInterval(timer);
  }, [fetchOverview, fetchSession]);

  useEffect(() => {
    if (!mobileDrawerOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setMobileDrawerOpen(false);
        menuBtnRef.current?.focus();
      }
    };
    const onResize = () => {
      if (window.innerWidth >= 768) {
        setMobileDrawerOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("resize", onResize);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("resize", onResize);
    };
  }, [mobileDrawerOpen]);

  const startCall = async () => {
    setCallError(null);
    setLiveEvents([]);
    setSessionDetail(null);
    setClientLatencies([]);
    setAgentVoiceState("connecting");
    try {
      const res = await fetch("/api/call/start", { method: "POST" });
      const data = await res.json();
      if (!res.ok) {
        setCallError(data.detail || "Could not start the voice call.");
        setAgentVoiceState("idle");
        return;
      }
      setSessionToken(data.session_token);
      if (data.token && data.url) {
        setLivekitConn({ url: data.url, token: data.token, roomName: data.room_name });
      } else {
        setCallError(data.warning || "Voice service credentials are not configured in .env yet.");
        setAgentVoiceState("idle");
      }
      fetchOverview();
    } catch (err) {
      setCallError(err instanceof Error ? err.message : "Could not reach clinic backend.");
      setAgentVoiceState("idle");
    }
  };

  const endCall = () => {
    setLivekitConn(null);
    setAgentVoiceState("idle");
  };

  const handleDataEvent = useCallback(
    (ev: CallEventItem) => {
      setLiveEvents((prev) => {
        if (prev.some((x) => x.id === ev.id && x.ts_iso === ev.ts_iso && x.event_type === ev.event_type)) {
          return prev;
        }
        return [...prev, ev];
      });

      const out = (ev.payload?.output ?? {}) as Record<string, unknown>;
      const shouldSyncDb =
        ev.event_type === "db_verified" ||
        ev.event_type === "reconciled" ||
        ev.event_type === "auth_verified" ||
        (ev.event_type === "state_change" &&
          (ev.payload?.state === "DB_VERIFIED" ||
            ev.payload?.state === "VERIFIED" ||
            ev.payload?.state === "HANDED_OFF")) ||
        (ev.event_type === "tool_result" &&
          (out.db_verified === true || out.verified === true || ev.payload?.tool === "create_handoff_ticket"));

      if (shouldSyncDb) {
        void fetchOverview();
        void fetchSession();
      }
    },
    [fetchOverview, fetchSession],
  );

  const copyPatientInfo = async (patientId: string, phone: string, pin: string) => {
    try {
      await navigator.clipboard.writeText(`My phone is ${phone} and PIN is ${pin}`);
      setCopiedPatientId(patientId);
      setTimeout(() => setCopiedPatientId((prev) => (prev === patientId ? null : prev)), 1800);
    } catch {
      // Clipboard unavailable
    }
  };

  const navigateById = (id: string) => {
    setActiveNavId(id);
    if (id === "call") {
      setSectionView("call");
    } else if (id === "metrics") {
      setSectionView("metrics");
    } else if (id === "patients") {
      setSectionView("patients");
    } else if (id.startsWith("pat-")) {
      setSectionView("patients");
      const pid = id.replace("pat-", "");
      const found = SYNTHETIC_CALLERS.find((p) => p.id === pid);
      if (found) void copyPatientInfo(found.id, found.phone, found.pin);
    } else if (id === "operator") {
      setSectionView("operator");
    } else if (id === "op-faults") {
      setOperatorTab("faults");
      setSectionView("operator");
    } else if (id === "op-handoff") {
      setOperatorTab("handoff");
      setSectionView("operator");
    } else if (id === "op-improve") {
      setOperatorTab("improve");
      setSectionView("operator");
    }
    setMobileDrawerOpen(false);
  };

  const handleSidebarNavigate = (item: GlassNavItem, event: MouseEvent<HTMLAnchorElement>) => {
    event.preventDefault();
    navigateById(item.id);
  };

  const mergedEvents = sessionDetail?.events?.length ? sessionDetail.events : liveEvents;
  const pendingHandoffs = (overview?.handoff_tickets ?? []).filter((t) => t.status === "PENDING");
  const presence = getPresenceStatus(Boolean(livekitConn), mergedEvents, pendingHandoffs.length);
  const verifiedPatient = getLiveVerifiedPatient(sessionDetail, mergedEvents);

  const sidebarGroups: GlassNavGroup[] = [
    {
      label: "Patient",
      items: [
        {
          id: "call",
          label: "Call",
          href: "#call",
          icon: <Phone />,
          badge: livekitConn ? "Live" : undefined,
        },
        {
          id: "patients",
          label: "Demo Patients",
          href: "#patients",
          icon: <Users />,
          children: SYNTHETIC_CALLERS.map((c) => ({
            id: `pat-${c.id}`,
            label: `${c.id} · PIN ${c.pin}`,
            href: `#pat-${c.id}`,
            icon: <Users />,
          })),
        },
      ],
    },
    {
      label: "Admin & Evals",
      items: [
        {
          id: "metrics",
          label: "Metrics & Cost",
          href: "#metrics",
          icon: <BarChart3 />,
        },
        {
          id: "operator",
          label: "Operator & Chaos",
          href: "#operator",
          icon: operatorUnlocked ? <Unlock /> : <Lock />,
          badge: pendingHandoffs.length > 0 ? `${pendingHandoffs.length} pending` : undefined,
          children: [
            { id: "op-faults", label: "Fault Injection", href: "#op-faults", icon: <AlertTriangle /> },
            {
              id: "op-handoff",
              label: pendingHandoffs.length > 0 ? `Handoff Queue (${pendingHandoffs.length})` : "Handoff Queue",
              href: "#op-handoff",
              icon: <Headphones />,
            },
            { id: "op-improve", label: "Self-Improvement", href: "#op-improve", icon: <Sparkles /> },
          ],
        },
      ],
    },
  ];

  const callerPanel = (
    <Caller
      connected={Boolean(livekitConn)}
      roomName={livekitConn?.roomName ?? null}
      verifiedPatientId={verifiedPatient.id}
      verifiedPatientName={verifiedPatient.name}
      callError={callError}
      onStartCall={startCall}
      onEndCall={endCall}
      onLatencySample={(ms) => setClientLatencies((prev) => [...prev, ms])}
      onDataEvent={handleDataEvent}
      onAgentStateChange={setAgentVoiceState}
      polledEvents={mergedEvents}
    />
  );

  return (
    <div style={{ position: "relative", minHeight: "100dvh", overflowX: "hidden" }}>
      {/* Low-GPU Ambient Shader Backdrop (opacity 0.25) + Dark Translucent Overlay */}
      <div
        style={{
          position: "fixed",
          inset: 0,
          zIndex: 0,
          pointerEvents: "none",
          background: "#060912",
        }}
        aria-hidden="true"
      >
        <div style={{ position: "absolute", inset: 0, opacity: 0.25 }}>
          <ShaderBackground />
        </div>
        <div
          style={{
            position: "absolute",
            inset: 0,
            background: "rgba(9, 13, 22, 0.72)",
          }}
        />
      </div>

      {/* Mobile Slide-Over Navigation Drawer (< 768px) */}
      {mobileDrawerOpen && (
        <div className="mobile-drawer-layer" role="presentation">
          <div
            className="mobile-drawer-backdrop"
            onClick={() => setMobileDrawerOpen(false)}
            aria-hidden="true"
          />
          <nav
            id="mobile-nav-drawer"
            className="mobile-drawer"
            role="dialog"
            aria-modal="true"
            aria-label="Clinic navigation drawer"
          >
            <div className="mobile-drawer-header">
              <div style={{ display: "flex", alignItems: "center", gap: 10, minWidth: 0 }}>
                <Loader
                  size="sm"
                  shape={presence.shape}
                  color={presence.color}
                  speed={presence.speed}
                  aria-label={`Presence: ${presence.label}`}
                />
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontWeight: 700, fontSize: 15, color: "var(--text)" }}>VeriDesk</div>
                  <div style={{ fontSize: 12, color: "var(--muted)" }}>{presence.label}</div>
                </div>
              </div>
              <button
                type="button"
                className="btn subtle mobile-icon-btn"
                onClick={() => setMobileDrawerOpen(false)}
                aria-label="Close navigation menu"
              >
                <X size={18} aria-hidden="true" />
              </button>
            </div>

            <div className="mobile-drawer-body">
              <div className="mobile-drawer-group-label">Patient</div>
              <button
                type="button"
                className={`mobile-nav-item ${sectionView === "call" ? "active" : ""}`}
                onClick={() => navigateById("call")}
              >
                <Phone size={16} aria-hidden="true" />
                <span>Call</span>
                {livekitConn && <span className="pill green" style={{ marginLeft: "auto" }}>Live</span>}
              </button>
              <button
                type="button"
                className={`mobile-nav-item ${sectionView === "patients" ? "active" : ""}`}
                onClick={() => navigateById("patients")}
              >
                <Users size={16} aria-hidden="true" />
                <span>Demo Patients</span>
              </button>

              <div className="mobile-drawer-group-label" style={{ marginTop: 12 }}>Admin & Evals</div>
              <button
                type="button"
                className={`mobile-nav-item ${sectionView === "metrics" ? "active" : ""}`}
                onClick={() => navigateById("metrics")}
              >
                <BarChart3 size={16} aria-hidden="true" />
                <span>Metrics & Cost</span>
              </button>
              <button
                type="button"
                className={`mobile-nav-item ${sectionView === "operator" ? "active" : ""}`}
                onClick={() => navigateById("operator")}
              >
                {operatorUnlocked ? <Unlock size={16} aria-hidden="true" /> : <Lock size={16} aria-hidden="true" />}
                <span>Operator & Chaos</span>
                {pendingHandoffs.length > 0 && (
                  <span className="pill amber" style={{ marginLeft: "auto" }}>{pendingHandoffs.length}</span>
                )}
              </button>

              <div className="mobile-drawer-sublist">
                <button
                  type="button"
                  className={`mobile-nav-subitem ${sectionView === "operator" && operatorTab === "faults" ? "active" : ""}`}
                  onClick={() => navigateById("op-faults")}
                >
                  <AlertTriangle size={14} aria-hidden="true" /> Fault Injection
                </button>
                <button
                  type="button"
                  className={`mobile-nav-subitem ${sectionView === "operator" && operatorTab === "handoff" ? "active" : ""}`}
                  onClick={() => navigateById("op-handoff")}
                >
                  <Headphones size={14} aria-hidden="true" /> Handoff Queue
                </button>
                <button
                  type="button"
                  className={`mobile-nav-subitem ${sectionView === "operator" && operatorTab === "improve" ? "active" : ""}`}
                  onClick={() => navigateById("op-improve")}
                >
                  <Sparkles size={14} aria-hidden="true" /> Self-Improvement
                </button>
              </div>
            </div>
          </nav>
        </div>
      )}

      <div className="app-shell">
        <header className="topbar">
          <div className="brand" style={{ minWidth: 0, flex: "1 1 auto" }}>
            <button
              ref={menuBtnRef}
              type="button"
              className="btn subtle mobile-menu-btn mobile-icon-btn"
              onClick={() => setMobileDrawerOpen(true)}
              aria-label="Open navigation menu"
              aria-expanded={mobileDrawerOpen}
              aria-controls="mobile-nav-drawer"
            >
              <Menu size={18} aria-hidden="true" />
            </button>
            <div className="brand-mark" aria-hidden="true">
              <ShieldCheck size={18} />
            </div>
            <div style={{ minWidth: 0 }}>
              <h1
                style={{
                  fontWeight: 750,
                  fontSize: 16,
                  margin: 0,
                  color: "var(--text)",
                  whiteSpace: "nowrap",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                }}
              >
                VeriDesk · Apex Care
              </h1>
              <div className="brand-subtitle" style={{ fontSize: 12, color: "var(--muted)" }}>
                Verified Voice Appointment Assistant
              </div>
            </div>
          </div>

          <span className={`pill ${presence.toneClass}`} style={{ flexShrink: 0 }} aria-live="polite">
            <Loader
              size="sm"
              shape={presence.shape}
              color={presence.color}
              speed={presence.speed}
              width={14}
              height={14}
            />
            {presence.label}
          </span>
        </header>

        <main className="workspace-main">
          <aside className="sidebar-col" aria-label="Navigation sidebar">
            <LiquidGlassExpandableSidebar
              groups={sidebarGroups}
              activeId={activeNavId}
              brand="VeriDesk"
              brandDetail={presence.label}
              brandIcon={
                <Loader
                  size="sm"
                  shape={presence.shape}
                  color={presence.color}
                  speed={presence.speed}
                  aria-label={`Presence: ${presence.label}`}
                />
              }
              theme="dark"
              accent="#2dd4bf"
              defaultExpanded={true}
              defaultClosedIds={["patients", "operator"]}
              accordion={true}
              glass={{ tint: "#0f172a", opacity: 0.88, blur: 0, saturation: 1.0, edge: 0.85, distortion: 0 }}
              style={{ "--gn-sidebar-inset": "106px" } as CSSProperties}
              onNavigate={handleSidebarNavigate}
            />
          </aside>

          <div className="center-stage">
            {/* Persistent 2-column Call View (stays mounted via CSS when switching tabs so live WebRTC call never drops) */}
            <div
              className="call-grid"
              style={{ display: sectionView === "call" ? undefined : "none" }}
            >
              <div className="call-col-left">
                {livekitConn ? (
                  <LiveKitRoom
                    serverUrl={livekitConn.url}
                    token={livekitConn.token}
                    connect={true}
                    audio={true}
                    video={false}
                    onDisconnected={() => {
                      setLivekitConn(null);
                      setAgentVoiceState("idle");
                    }}
                    style={{ display: "contents" }}
                  >
                    <RoomAudioRenderer />
                    <StartAudio label="Enable Speaker Audio" />
                    {callerPanel}
                  </LiveKitRoom>
                ) : (
                  callerPanel
                )}
              </div>

              <div className="call-col-right">
                <Ledger
                  connected={Boolean(livekitConn)}
                  agentVoiceState={agentVoiceState}
                  verifiedPatientId={verifiedPatient.id}
                  verifiedPatientName={verifiedPatient.name}
                  pendingHandoffCount={pendingHandoffs.length}
                  events={mergedEvents}
                  appointments={overview?.appointments ?? []}
                />
              </div>
            </div>

            {/* Sidebar Secondary Views (cleanly separated off the main Call screen) */}
            {sectionView !== "call" && (
              <div className="admin-panel-wrap">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="btn subtle"
                    style={{ minHeight: 44 }}
                    onClick={() => navigateById("call")}
                  >
                    <ArrowLeft size={14} aria-hidden="true" /> Back to Call
                  </button>
                  {livekitConn && (
                    <span className="pill green">Voice call active in background</span>
                  )}
                </div>

                {sectionView === "metrics" && (
                  <MetricsPanel
                    sessionDetail={sessionDetail}
                    events={mergedEvents}
                    overview={overview}
                    clientLatencies={clientLatencies}
                  />
                )}

                {sectionView === "patients" && (
                  <section className="card" aria-labelledby="demo-patients-heading">
                    <div className="card-header">
                      <h2 id="demo-patients-heading" className="card-title">
                        <Users size={16} color="#2dd4bf" aria-hidden="true" /> Demo Patients
                      </h2>
                      <span className="pill">Click to copy details</span>
                    </div>
                    <div style={{ fontSize: 13, color: "var(--muted)" }}>
                      Use any synthetic test caller below when VeriDesk asks for your phone number and 4-digit PIN.
                    </div>
                    {SYNTHETIC_CALLERS.map((p) => (
                      <div key={p.id} className="toggle-row">
                        <div style={{ minWidth: 0 }}>
                          <strong>
                            {p.id} · {p.name}
                          </strong>
                          <div style={{ fontSize: 12, color: "var(--muted)" }}>
                            Phone <code>{p.phone}</code> · PIN <code>{p.pin}</code> ({p.note})
                          </div>
                        </div>
                        <button
                          type="button"
                          className="btn"
                          style={{ minHeight: 44 }}
                          onClick={() => copyPatientInfo(p.id, p.phone, p.pin)}
                          aria-label={`Copy details for ${p.name}`}
                        >
                          {copiedPatientId === p.id ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
                          {copiedPatientId === p.id ? "Copied" : "Copy"}
                        </button>
                      </div>
                    ))}
                  </section>
                )}

                {sectionView === "operator" && (
                  <Operator
                    overview={overview}
                    connected={Boolean(livekitConn)}
                    events={mergedEvents}
                    onRefresh={() => {
                      fetchOverview();
                      fetchSession();
                    }}
                    onJoinAsOperator={(url, token, roomName) => setOperatorConn({ url, token, roomName })}
                    controlledTab={operatorTab}
                    onTabChange={setOperatorTab}
                    unlocked={operatorUnlocked}
                    onUnlockedChange={setOperatorUnlocked}
                  />
                )}
              </div>
            )}
          </div>
        </main>
      </div>

      {operatorConn && (
        <div className="operator-joined-toast">
          <LiveKitRoom
            serverUrl={operatorConn.url}
            token={operatorConn.token}
            connect={true}
            audio={true}
            video={false}
            onDisconnected={() => setOperatorConn(null)}
          >
            <RoomAudioRenderer />
            <span className="pill green">Operator Joined ({operatorConn.roomName})</span>
            <button type="button" className="btn danger" style={{ minHeight: 40 }} onClick={() => setOperatorConn(null)}>
              Leave Call
            </button>
          </LiveKitRoom>
        </div>
      )}
    </div>
  );
}
