import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { LiveKitRoom, RoomAudioRenderer, useMaybeRoomContext } from "@livekit/components-react";
import { AudioPresets, ConnectionState, type Room } from "livekit-client";
import {
  AlertTriangle,
  ArrowLeft,
  BarChart3,
  Check,
  Copy,
  FileText,
  Headphones,
  Lock,
  Menu,
  Phone,
  Settings,
  Sparkles,
  Stethoscope,
  Unlock,
  Users,
  WifiOff,
  X,
} from "lucide-react";
import {
  Caller,
  SYNTHETIC_CALLERS,
  type CallEndedSummaryData,
  type TranscriptEntry,
} from "./components/Caller.tsx";
import { Ledger, buildActionResults, deriveCurrentStatus, type MobileCallPane } from "./components/Ledger.tsx";
import type { LegalTab } from "./components/LegalModal.tsx";
import { WorkspaceSidebar, type WorkspaceNavGroup } from "./components/WorkspaceSidebar.tsx";
import { VeriDeskCrest } from "./components/ui/BrandMark.tsx";
import { Loader } from "./components/ui/loader.tsx";

const DoctorAdmin = lazy(() => import("./components/DoctorAdmin.tsx").then((m) => ({ default: m.DoctorAdmin })));
const LegalModal = lazy(() => import("./components/LegalModal.tsx").then((m) => ({ default: m.LegalModal })));
const MetricsPanel = lazy(() => import("./components/MetricsPanel.tsx").then((m) => ({ default: m.MetricsPanel })));
const Operator = lazy(() => import("./components/Operator.tsx").then((m) => ({ default: m.Operator })));
const SettingsModal = lazy(() => import("./components/SettingsModal.tsx").then((m) => ({ default: m.SettingsModal })));
import {
  classifyLiveKitFailure,
  classifyMediaError,
  unlockWebAudio,
  VOICE_AUDIO_CAPTURE_OPTIONS,
  type MediaIssue,
} from "./lib/media.ts";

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
  start_iso?: string;
  date_label: string;
  time_label: string;
  status: string;
  created_at?: string;
  updated_at?: string;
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
  task_completion_rate_pct?: number | null;
  false_confirmations: number;
  blocked_unverified_claims?: number;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  latest_waterfall?: LatencyWaterfall | null;
  total_cost_usd: number;
  cost_per_resolved_call_usd: number | null;
  cost_model?: string;
}

export interface ProposalValidation {
  ok?: boolean;
  valid: boolean;
  checks: string[];
  errors: string[];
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
  validation?: ProposalValidation;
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

export interface DoctorProfileItem {
  id: string;
  name: string;
  specialty: string;
  default_service: string;
  fee_inr: number;
  qualification?: string;
  license_number?: string;
  license_valid_until?: string;
  role_type?: string;
  bio_short?: string;
  available_slot_count?: number;
}

export interface OverviewResponse {
  providers: {
    speech_provider: string;
    llm_provider: string;
    livekit_configured: boolean;
  };
  doctors?: DoctorProfileItem[];
  metrics: OverviewMetrics;
  chaos: ChaosState;
  appointments: AppointmentItem[];
  handoff_tickets: HandoffTicketItem[];
  proposals: ProposalItem[];
  active_config_version: string;
  active_session_token?: string | null;
}

const DEFAULT_CLINIC_DOCTORS: DoctorProfileItem[] = [
  {
    id: "DOC-MEHTA",
    name: "Dr. Ananya Mehta (MD)",
    specialty: "General Physician (MD)",
    default_service: "Consultation",
    fee_inr: 500,
    qualification: "MBBS, MD (General Medicine)",
    license_number: "MMC-2018-44921",
    license_valid_until: "2029-12-31",
    role_type: "General Physician (MD)",
    bio_short: "General consultations, seasonal fever, BP/diabetes management & routine checkups.",
  },
  {
    id: "DOC-SHARMA",
    name: "Dr. Rohan Sharma (MD)",
    specialty: "General Physician (MD) & Dental Care",
    default_service: "Dental Cleaning & Consultation",
    fee_inr: 600,
    qualification: "MBBS, MD (Internal Medicine) · BDS",
    license_number: "MMC-2019-51804",
    license_valid_until: "2029-12-31",
    role_type: "General Physician (MD)",
    bio_short: "General consultations (MD), preventive checkups & dental cleaning procedures.",
  },
  {
    id: "DOC-NAIR",
    name: "Dr. Priya Nair (Specialist)",
    specialty: "Specialist · Diagnostics & Pathology",
    default_service: "Blood Panel & Specialist Consultation",
    fee_inr: 400,
    qualification: "MBBS, DM (Pathology & Specialist Care)",
    license_number: "MMC-2016-33109",
    license_valid_until: "2029-12-31",
    role_type: "Specialist",
    bio_short: "Specialist consultations, complex diagnostics & fasting blood panels.",
  },
];

type SectionView = "call" | "metrics" | "patients" | "operator" | "doctor-admin";

interface NetworkNotice {
  kind: "offline" | "rate_limit" | "livekit";
  message: string;
}

const BASE_POLL_MS = 1800;
const ACTIVE_CALL_POLL_MS = 4000;
const MAX_BACKOFF_MS = 20000;

const LIVEKIT_ROOM_OPTIONS = {
  adaptiveStream: false,
  dynacast: false,
  disconnectOnPageLeave: true,
  audioCaptureDefaults: VOICE_AUDIO_CAPTURE_OPTIONS,
  publishDefaults: {
    audioPreset: AudioPresets.speech,
    dtx: false,
    red: true,
  },
};

function deriveEventAgentState(events: CallEventItem[]): string {
  if (!events.length) return "idle";
  const maxTurnId = events.reduce((max, ev) => (ev.turn_id > max ? ev.turn_id : max), -1);
  const turnEvents = events.filter((ev) => ev.turn_id === maxTurnId);
  const stateChanges = turnEvents.filter((ev) => ev.event_type === "state_change");
  const latestState = stateChanges.length ? String(stateChanges[stateChanges.length - 1].payload?.state ?? "") : "";

  if (latestState === "LISTENING") return "listening";
  if (latestState === "THINKING" || latestState === "LISTENING_DONE" || latestState === "UNKNOWN") return "thinking";
  if (latestState === "SPEAKING" || latestState === "DB_VERIFIED" || latestState === "VERIFIED" || latestState === "PROPOSED") {
    return "speaking";
  }
  if (latestState === "IDLE") return "idle";
  return "thinking";
}

function getPresenceStatus(
  connected: boolean,
  events: CallEventItem[],
  pendingHandoffCount: number,
  voiceState: string,
): { color: string; shape: "sphere" | "ripple"; speed: number; label: string; toneClass: string } {
  if (connected && voiceState === "reconnecting") {
    return {
      color: "#f59e0b",
      shape: "ripple",
      speed: 1.4,
      label: "Reconnecting",
      toneClass: "amber",
    };
  }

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

const LEGACY_PATIENT_HINT_STORAGE_KEY = "veridesk.patient_hint";

interface PatientDisplayHint {
  patientId: string;
  patientName?: string | null;
  phone?: string | null;
}

function getLiveVerifiedPatient(
  sessionDetail: SessionDetail | null,
  events: CallEventItem[],
): { id: string | null; name: string | null; phone: string | null } {
  const fromSession = sessionDetail?.session.verified_patient_id ?? null;
  let id = fromSession;
  let name: string | null = null;
  let phone: string | null = null;

  for (const ev of events) {
    if (ev.event_type === "auth_verified") {
      if (typeof ev.payload?.patient_id === "string") id = ev.payload.patient_id;
      if (typeof ev.payload?.patient_name === "string") name = ev.payload.patient_name;
    } else if (
      ev.event_type === "tool_result" &&
      (ev.payload?.tool === "verify_caller" || ev.payload?.tool === "register_patient")
    ) {
      const out = (ev.payload?.output ?? {}) as Record<string, unknown>;
      if (out.verified === true) {
        if (typeof out.patient_id === "string") id = out.patient_id;
        if (typeof out.patient_name === "string") name = out.patient_name;
        if (typeof out.phone === "string") phone = out.phone;
      }
    }
  }

  if (id) {
    const matched = SYNTHETIC_CALLERS.find((p) => p.id === id);
    if (matched) {
      if (!name) name = matched.name;
      if (!phone) phone = matched.phone;
    }
  }
  return { id, name, phone };
}

function RoomInstanceBridge({ onRoomChange }: { onRoomChange: (room: Room | undefined) => void }) {
  const room = useMaybeRoomContext();
  useEffect(() => {
    onRoomChange(room);
    return () => onRoomChange(undefined);
  }, [room, onRoomChange]);
  return null;
}

export default function App() {
  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [sessionToken, setSessionToken] = useState<string | null>(null);
  const [ownCallSecret, setOwnCallSecret] = useState<string | null>(null);
  const [sessionDetail, setSessionDetail] = useState<SessionDetail | null>(null);
  const [livekitConn, setLivekitConn] = useState<{
    url: string;
    token: string;
    roomName: string;
    sessionToken: string;
    callSecret: string | null;
  } | null>(null);
  const [callActive, setCallActive] = useState(false);
  const [roomReady, setRoomReady] = useState(false);
  const [operatorConn, setOperatorConn] = useState<{ url: string; token: string; roomName: string } | null>(null);
  const [clientLatencies, setClientLatencies] = useState<number[]>([]);
  const [startingCall, setStartingCall] = useState(false);
  const [callError, setCallError] = useState<string | null>(null);
  const [mediaIssue, setMediaIssue] = useState<MediaIssue | null>(null);
  const [preservedTranscripts, setPreservedTranscripts] = useState<TranscriptEntry[]>([]);
  const [liveEvents, setLiveEvents] = useState<CallEventItem[]>([]);
  const [agentVoiceState, setAgentVoiceState] = useState<string>("idle");
  const [networkNotice, setNetworkNotice] = useState<NetworkNotice | null>(null);

  const [activeNavId, setActiveNavId] = useState<string>("call");
  const [sectionView, setSectionView] = useState<SectionView>("call");
  const [operatorTab, setOperatorTab] = useState<"faults" | "handoff" | "improve">("faults");
  const [operatorUnlocked, setOperatorUnlocked] = useState(false);
  const [doctorAuth, setDoctorAuth] = useState<{ token: string; doctor: DoctorProfileItem } | null>(null);
  const [copiedPatientId, setCopiedPatientId] = useState<string | null>(null);
  const [mobileDrawerOpen, setMobileDrawerOpen] = useState(false);
  const [mobileCallTab, setMobileCallTab] = useState<MobileCallPane>("conversation");
  const [legalTab, setLegalTab] = useState<LegalTab | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [patientHint, setPatientHint] = useState<PatientDisplayHint | null>(null);
  const [callEndedSummary, setCallEndedSummary] = useState<CallEndedSummaryData | null>(null);

  const menuBtnRef = useRef<HTMLButtonElement>(null);
  const lastOverviewJsonRef = useRef<string>("");
  const lastSessionJsonRef = useRef<string>("");
  const userEndedCallRef = useRef<boolean>(false);
  const preserveOnNextStartRef = useRef<boolean>(false);
  const baselineRemoteTokenRef = useRef<string | null | undefined>(undefined);
  const latestTranscriptsRef = useRef<TranscriptEntry[]>([]);
  const latestEventsRef = useRef<CallEventItem[]>([]);
  const latestAppointmentsRef = useRef<AppointmentItem[]>([]);
  const latestVerifiedNameRef = useRef<string | null>(null);
  const hasConnectedOnceRef = useRef<boolean>(false);
  const consecutiveFailuresRef = useRef<number>(0);
  const standbyPreparingRef = useRef<boolean>(false);
  const standbyAbortRef = useRef<AbortController | null>(null);
  const activeRoomRef = useRef<Room | undefined>(undefined);
  const callActiveRef = useRef<boolean>(false);

  const handleRoomInstanceChange = useCallback((room: Room | undefined) => {
    activeRoomRef.current = room;
  }, []);

  useEffect(() => {
    callActiveRef.current = callActive;
  }, [callActive]);

  const syncBackend = useCallback(
    async (overrideToken?: string | null, overrideSecret?: string | null): Promise<number> => {
      try {
        const effectiveToken = overrideToken !== undefined ? overrideToken : sessionToken;
        const effectiveSecret = overrideSecret !== undefined ? overrideSecret : ownCallSecret;
        const capHeaders: Record<string, string> = {};
        if (effectiveSecret) {
          capHeaders["X-Call-Secret"] = effectiveSecret;
        }
        const ovUrl = effectiveToken
          ? `/api/overview?session_token=${encodeURIComponent(effectiveToken)}`
          : "/api/overview";
        const ovRes = await fetch(ovUrl, { headers: capHeaders });
        if (ovRes.status === 429) {
          const retrySec = Math.max(2, Number(ovRes.headers.get("Retry-After")) || 10);
          consecutiveFailuresRef.current += 1;
          setNetworkNotice({
            kind: "rate_limit",
            message: `Sync paused briefly due to high request volume — resuming in ${retrySec}s.`,
          });
          return retrySec * 1000;
        }
        if (!ovRes.ok) {
          throw new Error(`HTTP ${ovRes.status}`);
        }
        const data: OverviewResponse = await ovRes.json();
        const ovJson = JSON.stringify(data);
        if (ovJson !== lastOverviewJsonRef.current) {
          lastOverviewJsonRef.current = ovJson;
          setOverview(data);
        }

        // On fresh load/reload, record the existing DB session token as baseline so an old call
        // or mock run never pre-populates Verified patient state until a new call starts.
        if (baselineRemoteTokenRef.current === undefined) {
          baselineRemoteTokenRef.current = data.active_session_token ?? null;
        }
        const newlyStartedRemoteToken =
          overrideToken === undefined &&
          data.active_session_token &&
          data.active_session_token !== baselineRemoteTokenRef.current
            ? data.active_session_token
            : null;

        const targetToken = callActive ? effectiveToken : (effectiveToken ?? newlyStartedRemoteToken);
        if (targetToken) {
          if (!callActive && targetToken !== effectiveToken) {
            setSessionToken(targetToken);
          }
          const sessHeaders: Record<string, string> = {};
          if (effectiveSecret && targetToken === effectiveToken) {
            sessHeaders["X-Call-Secret"] = effectiveSecret;
          }
          const sRes = await fetch(`/api/session/${targetToken}`, { headers: sessHeaders });
          if (sRes.status === 429) {
            const retrySec = Math.max(2, Number(sRes.headers.get("Retry-After")) || 10);
            setNetworkNotice({
              kind: "rate_limit",
              message: `Session sync paused briefly — resuming in ${retrySec}s.`,
            });
            return retrySec * 1000;
          }
          if (sRes.ok) {
            const sData: SessionDetail = await sRes.json();
            const sJson = JSON.stringify(sData);
            if (sJson !== lastSessionJsonRef.current) {
              lastSessionJsonRef.current = sJson;
              setSessionDetail(sData);
            }
          }
        }

        consecutiveFailuresRef.current = 0;
        hasConnectedOnceRef.current = true;
        setNetworkNotice((prev) => (prev?.kind === "livekit" ? prev : null));
        return callActive ? ACTIVE_CALL_POLL_MS : BASE_POLL_MS;
      } catch {
        const fails = consecutiveFailuresRef.current + 1;
        consecutiveFailuresRef.current = fails;
        const delay = Math.min(MAX_BACKOFF_MS, BASE_POLL_MS * Math.pow(2, Math.min(fails - 1, 3)));
        if (fails >= 2) {
          setNetworkNotice({
            kind: "offline",
            message: hasConnectedOnceRef.current
              ? `Lost connection to clinic backend — retrying automatically (${Math.round(delay / 1000)}s)…`
              : `Clinic backend API (:8000) is not running — retrying (${Math.round(delay / 1000)}s). Start FastAPI backend to sync bookings & calls.`,
          });
        }
        return delay;
      }
    },
    [sessionToken, ownCallSecret, callActive],
  );

  // Clear any legacy localStorage patient hint so every fresh page load starts unverified.
  useEffect(() => {
    try {
      window.localStorage?.removeItem(LEGACY_PATIENT_HINT_STORAGE_KEY);
    } catch {
      // Storage unavailable
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    let timerId: number | undefined;

    const tick = async () => {
      if (typeof document !== "undefined" && document.visibilityState === "hidden") {
        if (!cancelled) {
          timerId = window.setTimeout(() => {
            void tick();
          }, ACTIVE_CALL_POLL_MS);
        }
        return;
      }
      const nextDelay = await syncBackend();
      if (!cancelled) {
        timerId = window.setTimeout(() => {
          void tick();
        }, nextDelay);
      }
    };

    void tick();
    const onVisibility = () => {
      if (document.visibilityState === "visible" && !cancelled) {
        void syncBackend();
      }
    };
    const onOnline = () => {
      consecutiveFailuresRef.current = 0;
      setNetworkNotice((prev) => (prev?.kind === "offline" ? null : prev));
      void syncBackend();
    };
    const onOffline = () => {
      setNetworkNotice({
        kind: "offline",
        message: "Offline — waiting for Wi-Fi or cellular data. Your transcript and appointments are preserved.",
      });
    };
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      cancelled = true;
      if (timerId !== undefined) window.clearTimeout(timerId);
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, [syncBackend]);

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

  const handleSnapshotTranscripts = useCallback((entries: TranscriptEntry[]) => {
    latestTranscriptsRef.current = entries;
  }, []);

  // Background WebRTC standby pre-connect: keeps room + ICE + worker agent ready before Start Call is tapped.
  useEffect(() => {
    if (!overview?.providers?.livekit_configured) return;
    if (livekitConn || callActive || startingCall || standbyPreparingRef.current) return;
    let cancelled = false;
    const abortCtrl = new AbortController();
    standbyAbortRef.current = abortCtrl;
    standbyPreparingRef.current = true;

    const timer = window.setTimeout(async () => {
      try {
        const res = await fetch("/api/call/start?standby=true", {
          method: "POST",
          signal: abortCtrl.signal,
        });
        if (!res.ok || cancelled || abortCtrl.signal.aborted) return;
        const data = await res.json();
        if (cancelled || abortCtrl.signal.aborted) return;
        if (data.token && data.url && data.session_token) {
          const nextSecret = typeof data.call_secret === "string" ? data.call_secret : null;
          setRoomReady(false);
          setLivekitConn({
            url: data.url,
            token: data.token,
            roomName: data.room_name,
            sessionToken: data.session_token,
            callSecret: nextSecret,
          });
        }
      } catch {
        // Non-blocking: Start Call still connects directly on demand
      } finally {
        standbyPreparingRef.current = false;
        if (standbyAbortRef.current === abortCtrl) {
          standbyAbortRef.current = null;
        }
      }
    }, 180);

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      abortCtrl.abort();
      standbyPreparingRef.current = false;
    };
  }, [overview?.providers?.livekit_configured, livekitConn, callActive, startingCall]);

  const startCall = async () => {
    if (startingCall || callActive) return;
    unlockWebAudio();
    standbyAbortRef.current?.abort();
    userEndedCallRef.current = false;
    setCallEndedSummary(null);
    setCallError(null);
    setMediaIssue(null);
    setNetworkNotice(null);

    const keepTranscript = preserveOnNextStartRef.current;
    preserveOnNextStartRef.current = false;
    if (!keepTranscript) {
      setPreservedTranscripts([]);
      latestTranscriptsRef.current = [];
      setLiveEvents([]);
      lastSessionJsonRef.current = "";
      setSessionDetail(null);
      setClientLatencies([]);
    }

    // Fast path: standby WebRTC room is already connected in background -> activate & capture mic inside click gesture!
    if (livekitConn) {
      const tok = livekitConn.sessionToken;
      const sec = livekitConn.callSecret;
      const room = activeRoomRef.current;
      if (room) {
        void room.startAudio().catch(() => {});
        if (room.state === ConnectionState.Connected) {
          try {
            const packet = new TextEncoder().encode(JSON.stringify({ type: "call_activate" }));
            void room.localParticipant.publishData(packet, { topic: "veridesk.control", reliable: true }).catch(() => {});
          } catch {
            // ConnectedCaller also guarantees call_activate idempotently
          }
          void room.localParticipant
            .setMicrophoneEnabled(true, VOICE_AUDIO_CAPTURE_OPTIONS)
            .then(() => setMediaIssue(null))
            .catch((err) => setMediaIssue(classifyMediaError(err)));
        }
      }
      setSessionToken(tok);
      setOwnCallSecret(sec);
      setAgentVoiceState("connecting");
      setCallActive(true);
      void fetch(`/api/call/${encodeURIComponent(tok)}/activate`, {
        method: "POST",
        headers: sec ? { "X-Call-Secret": sec } : {},
      }).catch(() => {});
      void syncBackend(tok, sec);
      return;
    }

    // Fallback path: user tapped before background pre-connect finished -> connect directly now.
    setStartingCall(true);
    setAgentVoiceState("connecting");
    try {
      const res = await fetch("/api/call/start", { method: "POST" });
      if (res.status === 429) {
        const retrySec = Number(res.headers.get("Retry-After")) || 10;
        setCallError(`Too many call starts right now. Please wait ${retrySec}s and try again.`);
        setAgentVoiceState("idle");
        return;
      }
      const data = await res.json();
      if (!res.ok) {
        setCallError(data.detail || "Could not start the voice call.");
        setAgentVoiceState("idle");
        return;
      }
      const nextSecret = typeof data.call_secret === "string" ? data.call_secret : null;
      setSessionToken(data.session_token);
      setOwnCallSecret(nextSecret);
      if (data.token && data.url) {
        setRoomReady(false);
        setLivekitConn({
          url: data.url,
          token: data.token,
          roomName: data.room_name,
          sessionToken: data.session_token,
          callSecret: nextSecret,
        });
        setCallActive(true);
      } else {
        setCallError(data.warning || "Voice service credentials are not configured in .env yet.");
        setAgentVoiceState("idle");
      }
      void syncBackend(data.session_token, nextSecret);
    } catch (err) {
      setCallError(err instanceof Error ? err.message : "Could not reach clinic backend.");
      setAgentVoiceState("idle");
    } finally {
      setStartingCall(false);
    }
  };

  const capturePostCallSummary = useCallback(() => {
    const evs = latestEventsRef.current;
    const hasActionOrBooking = evs.some((ev) => {
      if (ev.event_type === "db_verified" || ev.event_type === "reconciled") return true;
      if (ev.event_type === "tool_result") {
        const out = (ev.payload?.output ?? {}) as Record<string, unknown>;
        return out.db_verified === true || Boolean(out.ticket_id);
      }
      return false;
    });
    if (hasActionOrBooking) {
      setCallEndedSummary({
        events: [...evs],
        appointments: [...latestAppointmentsRef.current],
        patientName: latestVerifiedNameRef.current,
      });
    }
  }, []);

  const endCall = () => {
    userEndedCallRef.current = true;
    preserveOnNextStartRef.current = false;
    capturePostCallSummary();
    baselineRemoteTokenRef.current = overview?.active_session_token ?? sessionToken ?? null;
    setCallActive(false);
    setPreservedTranscripts([]);
    latestTranscriptsRef.current = [];
    setLiveEvents([]);
    lastSessionJsonRef.current = "";
    setSessionDetail(null);
    setSessionToken(null);
    setPatientHint(null);
    setMediaIssue(null);
    setRoomReady(false);
    setLivekitConn(null);
    setOwnCallSecret(null);
    setClientLatencies([]);
    setAgentVoiceState("idle");
    setNetworkNotice((prev) => (prev?.kind === "livekit" ? null : prev));
    void syncBackend(null, null);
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

      if (shouldSyncDb && consecutiveFailuresRef.current === 0) {
        void syncBackend();
      }
    },
    [syncBackend],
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
    if (id === "settings") {
      setSettingsOpen(true);
      setMobileDrawerOpen(false);
      return;
    }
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
    } else if (id === "doctor-admin") {
      setSectionView("doctor-admin");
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

  const mergedEvents = sessionDetail?.events?.length ? sessionDetail.events : liveEvents;
  const simulationActive = !callActive && mergedEvents.length > 0;
  const effectiveConnected = callActive || simulationActive;
  const effectiveVoiceState = callActive ? agentVoiceState : deriveEventAgentState(mergedEvents);
  const pendingHandoffs = (overview?.handoff_tickets ?? []).filter((t) => t.status === "PENDING");
  const presence = getPresenceStatus(effectiveConnected, mergedEvents, pendingHandoffs.length, effectiveVoiceState);
  const liveVerified = getLiveVerifiedPatient(sessionDetail, mergedEvents);
  const activeVerifiedId = effectiveConnected ? liveVerified.id : null;
  const activeVerifiedName =
    effectiveConnected ? (liveVerified.name ?? patientHint?.patientName ?? null) : null;

  latestEventsRef.current = mergedEvents;
  latestAppointmentsRef.current = overview?.appointments ?? [];
  latestVerifiedNameRef.current = activeVerifiedName;

  const dbReceiptCount = mergedEvents.filter((ev) => {
    if (ev.event_type === "db_verified" || ev.event_type === "reconciled") return true;
    if (ev.event_type === "tool_result") {
      const out = (ev.payload?.output ?? {}) as Record<string, unknown>;
      return out.db_verified === true;
    }
    return false;
  }).length;
  const lastDbReceiptCountRef = useRef(0);
  useEffect(() => {
    if (dbReceiptCount > lastDbReceiptCountRef.current) {
      lastDbReceiptCountRef.current = dbReceiptCount;
      void syncBackend();
    } else if (dbReceiptCount < lastDbReceiptCountRef.current) {
      lastDbReceiptCountRef.current = dbReceiptCount;
    }
  }, [dbReceiptCount, syncBackend]);

  const prevVerifiedIdRef = useRef<string | null>(null);
  useEffect(() => {
    if (activeVerifiedId !== prevVerifiedIdRef.current) {
      prevVerifiedIdRef.current = activeVerifiedId;
      void syncBackend();
    }
  }, [activeVerifiedId, syncBackend]);

  // Keep in-memory display hint strictly scoped to the active call session; never persist to localStorage.
  useEffect(() => {
    if (!liveVerified.id) {
      setPatientHint(null);
      return;
    }
    const nextHint: PatientDisplayHint = {
      patientId: liveVerified.id,
      patientName: liveVerified.name,
      phone: liveVerified.phone ?? patientHint?.phone ?? null,
    };
    setPatientHint((prev) =>
      prev?.patientId === nextHint.patientId &&
      prev?.patientName === nextHint.patientName &&
      prev?.phone === nextHint.phone
        ? prev
        : nextHint,
    );
  }, [liveVerified.id, liveVerified.name, liveVerified.phone, patientHint?.phone]);

  const handleDoctorAuthSuccess = useCallback((token: string, doctor: DoctorProfileItem) => {
    setDoctorAuth({ token, doctor });
  }, []);

  const handleDoctorAuthClear = useCallback(() => {
    setDoctorAuth(null);
  }, []);

  const handleDoctorOverviewRefresh = useCallback(() => {
    void syncBackend();
  }, [syncBackend]);

  const ledgerStatus = deriveCurrentStatus(
    effectiveConnected,
    effectiveVoiceState,
    mergedEvents,
    pendingHandoffs.length,
  );
  const ledgerActions = buildActionResults(mergedEvents);
  const clinicDoctors = useMemo(
    () => (overview?.doctors?.length ? overview.doctors : DEFAULT_CLINIC_DOCTORS),
    [overview?.doctors],
  );
  const mobileStatusSummary = useMemo(
    () => ({ label: ledgerStatus.title, toneClass: ledgerStatus.toneClass }),
    [ledgerStatus.title, ledgerStatus.toneClass],
  );
  const handleDismissCallSummary = useCallback(() => setCallEndedSummary(null), []);
  const handleLatencySample = useCallback((ms: number) => setClientLatencies((prev) => [...prev, ms]), []);
  const handleOpenMobileProof = useCallback(() => setMobileCallTab("proof"), []);
  const visibleAppointmentCount = activeVerifiedId
    ? (overview?.appointments ?? []).filter((a) => a.patient_id === activeVerifiedId).length
    : (overview?.appointments ?? []).length;

  const sidebarGroups: WorkspaceNavGroup[] = [
    {
      label: "Patient",
      items: [
        {
          id: "call",
          label: "Voice Desk",
          icon: <Phone size={15} />,
          badge: callActive ? "Live" : undefined,
          badgeTone: "live",
        },
        {
          id: "patients",
          label: "Demo Patients",
          icon: <Users size={15} />,
          children: SYNTHETIC_CALLERS.map((c) => ({
            id: `pat-${c.id}`,
            label: `${c.id} · PIN ${c.pin}`,
            icon: <Users size={13} />,
          })),
        },
      ],
    },
    {
      label: "Console",
      items: [
        {
          id: "metrics",
          label: "Metrics & Cost",
          icon: <BarChart3 size={15} />,
        },
        {
          id: "doctor-admin",
          label: "Admin Panel (Doctors)",
          icon: <Stethoscope size={15} />,
          badge: doctorAuth ? "Signed in" : undefined,
          badgeTone: "live",
        },
        {
          id: "operator",
          label: "Operator & Chaos",
          icon: operatorUnlocked ? <Unlock size={15} /> : <Lock size={15} />,
          badge: pendingHandoffs.length > 0 ? String(pendingHandoffs.length) : undefined,
          badgeTone: "amber",
          children: [
            { id: "op-faults", label: "Fault Injection", icon: <AlertTriangle size={13} /> },
            {
              id: "op-handoff",
              label: pendingHandoffs.length > 0 ? `Handoff Queue (${pendingHandoffs.length})` : "Handoff Queue",
              icon: <Headphones size={13} />,
            },
            { id: "op-improve", label: "Self-Improvement", icon: <Sparkles size={13} /> },
          ],
        },
        {
          id: "settings",
          label: "Settings",
          icon: <Settings size={15} />,
        },
      ],
    },
  ];

  const callerPanel = (
    <Caller
      connected={callActive}
      roomPreconnected={Boolean(livekitConn) && roomReady}
      hasRoomContext={Boolean(livekitConn)}
      livekitConfigured={overview ? Boolean(overview.providers?.livekit_configured) : undefined}
      startingCall={startingCall}
      roomName={livekitConn?.roomName ?? null}
      sessionToken={sessionToken}
      callSecret={ownCallSecret}
      doctors={clinicDoctors}
      verifiedPatientId={activeVerifiedId}
      verifiedPatientName={activeVerifiedName}
      callError={callError}
      mediaIssue={mediaIssue}
      preservedTranscripts={preservedTranscripts}
      callEndedSummary={callEndedSummary}
      onDismissCallSummary={handleDismissCallSummary}
      onStartCall={() => void startCall()}
      onRetryMic={() => void startCall()}
      onMediaIssue={setMediaIssue}
      onSnapshotTranscripts={handleSnapshotTranscripts}
      onEndCall={endCall}
      onLatencySample={handleLatencySample}
      onDataEvent={handleDataEvent}
      onAgentStateChange={setAgentVoiceState}
      polledEvents={mergedEvents}
      mobileHidden={mobileCallTab !== "conversation"}
      mobileStatusSummary={mobileStatusSummary}
      onOpenMobileProof={handleOpenMobileProof}
    />
  );

  const viewTitle =
    sectionView === "call"
      ? "Voice Reception"
      : sectionView === "metrics"
        ? "Metrics & Unit Economics"
        : sectionView === "patients"
          ? "Synthetic Test Callers"
          : sectionView === "doctor-admin"
            ? "Doctor Admin Panel"
            : "Operator & Chaos Controls";

  return (
    <div className="studio-shell">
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
                <span className="rail-crest-box">
                  <VeriDeskCrest size={20} />
                </span>
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontWeight: 700, fontSize: 15, color: "var(--ink-primary)" }}>VeriDesk</div>
                  <div style={{ fontSize: 12, color: "var(--ink-muted)" }}>{presence.label}</div>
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

            <div className="mobile-drawer-body" style={{ flex: 1 }}>
              <div className="mobile-drawer-group-label">Patient</div>
              <button
                type="button"
                className={`mobile-nav-item ${sectionView === "call" ? "active" : ""}`}
                onClick={() => navigateById("call")}
              >
                <Phone size={16} aria-hidden="true" />
                <span>Voice Desk</span>
                {callActive && <span className="pill green" style={{ marginLeft: "auto" }}>Live</span>}
              </button>
              <button
                type="button"
                className={`mobile-nav-item ${sectionView === "patients" ? "active" : ""}`}
                onClick={() => navigateById("patients")}
              >
                <Users size={16} aria-hidden="true" />
                <span>Demo Patients</span>
              </button>

              <div className="mobile-drawer-group-label" style={{ marginTop: 12 }}>Console</div>
              <button
                type="button"
                className={`mobile-nav-item ${sectionView === "metrics" ? "active" : ""}`}
                onClick={() => navigateById("metrics")}
              >
                <BarChart3 size={16} aria-hidden="true" />
                <span>Metrics &amp; Cost</span>
              </button>
              <button
                type="button"
                className={`mobile-nav-item ${sectionView === "doctor-admin" ? "active" : ""}`}
                onClick={() => navigateById("doctor-admin")}
              >
                <Stethoscope size={16} aria-hidden="true" />
                <span>Admin Panel (Doctors)</span>
                {doctorAuth && <span className="pill green" style={{ marginLeft: "auto" }}>Signed in</span>}
              </button>
              <button
                type="button"
                className={`mobile-nav-item ${sectionView === "operator" ? "active" : ""}`}
                onClick={() => navigateById("operator")}
              >
                {operatorUnlocked ? <Unlock size={16} aria-hidden="true" /> : <Lock size={16} aria-hidden="true" />}
                <span>Operator &amp; Chaos</span>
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

              <button
                type="button"
                className="mobile-nav-item"
                style={{ marginTop: 6 }}
                onClick={() => navigateById("settings")}
              >
                <Settings size={16} aria-hidden="true" />
                <span>Settings · Reset PIN</span>
              </button>

              <div
                style={{
                  marginTop: "auto",
                  paddingTop: 12,
                  borderTop: "1px solid var(--line-hairline)",
                  display: "flex",
                  flexDirection: "column",
                  gap: 4,
                }}
              >
                <button
                  type="button"
                  className="mobile-nav-item"
                  onClick={() => {
                    setMobileDrawerOpen(false);
                    setLegalTab("terms");
                  }}
                >
                  <FileText size={16} aria-hidden="true" />
                  <span>Terms &amp; Conditions</span>
                </button>
                <button
                  type="button"
                  className="mobile-nav-item"
                  onClick={() => {
                    setMobileDrawerOpen(false);
                    setLegalTab("privacy");
                  }}
                >
                  <Lock size={16} aria-hidden="true" />
                  <span>Privacy Policy</span>
                </button>
              </div>
            </div>
          </nav>
        </div>
      )}

      <div className="studio-workspace">
        <WorkspaceSidebar
          groups={sidebarGroups}
          activeId={activeNavId}
          statusLabel={presence.label}
          statusToneClass={presence.toneClass}
          onNavigate={navigateById}
          onOpenLegal={setLegalTab}
        />

        <div className="studio-main">
          <header className="studio-topbar">
            <div className="topbar-left">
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

              <div className="topbar-brand-mobile">
                <span className="rail-crest-box" style={{ width: 32, height: 32 }}>
                  <VeriDeskCrest size={18} />
                </span>
                <span
                  style={{
                    fontWeight: 700,
                    fontSize: 15,
                    letterSpacing: "-0.02em",
                    color: "var(--ink-primary)",
                    whiteSpace: "nowrap",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                  }}
                >
                  VeriDesk
                </span>
              </div>

              <div className="topbar-context">
                <h1 className="topbar-title">{viewTitle}</h1>
                <span className="topbar-divider" aria-hidden="true" />
                <span className="topbar-meta">Proof-Before-Promise Verification Gate</span>
              </div>
            </div>

            <div className="topbar-right">
              <span className="clinic-chip">
                <Stethoscope size={13} color="#2dd4bf" aria-hidden="true" />
                Apex Care · Vasai West
              </span>
              <span className={`presence-readout ${presence.toneClass}`} aria-live="polite">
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
            </div>
          </header>

          {networkNotice && (
            <div className="network-banner" role="status" aria-live="polite">
              <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                <WifiOff size={15} aria-hidden="true" />
                {networkNotice.message}
              </span>
              <button
                type="button"
                className="btn subtle"
                style={{ minHeight: 34, padding: "0 10px", fontSize: 12, flexShrink: 0 }}
                onClick={() => setNetworkNotice(null)}
              >
                Dismiss
              </button>
            </div>
          )}

          <main className="studio-content">
            {sectionView === "call" && (
              <div className="mobile-desk-tabs" role="tablist" aria-label="Voice desk panels">
                <button
                  type="button"
                  role="tab"
                  aria-selected={mobileCallTab === "conversation"}
                  className={`mobile-desk-tab ${mobileCallTab === "conversation" ? "active" : ""}`}
                  onClick={() => setMobileCallTab("conversation")}
                >
                  <span>Conversation</span>
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={mobileCallTab === "proof"}
                  className={`mobile-desk-tab ${mobileCallTab === "proof" ? "active" : ""}`}
                  onClick={() => setMobileCallTab("proof")}
                >
                  <span>Action History</span>
                  <span className="mobile-tab-count">{ledgerActions.length}</span>
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={mobileCallTab === "appointments"}
                  className={`mobile-desk-tab ${mobileCallTab === "appointments" ? "active" : ""}`}
                  onClick={() => setMobileCallTab("appointments")}
                >
                  <span>Bookings</span>
                  <span className="mobile-tab-count">{visibleAppointmentCount}</span>
                </button>
              </div>
            )}

            {/* Persistent Split Call View (kept mounted via CSS so active WebRTC audio never drops) */}
            <div className="call-grid-layout" style={{ display: sectionView === "call" ? undefined : "none" }}>
              {livekitConn ? (
                <LiveKitRoom
                  key={livekitConn.roomName}
                  serverUrl={livekitConn.url}
                  token={livekitConn.token}
                  connect={true}
                  audio={false}
                  options={LIVEKIT_ROOM_OPTIONS}
                  video={false}
                  onConnected={() => {
                    setRoomReady(true);
                  }}
                  onMediaDeviceFailure={(failure) => {
                    if (callActiveRef.current) {
                      setMediaIssue(classifyLiveKitFailure(failure));
                    }
                  }}
                  onError={() => {
                    if (callActiveRef.current) {
                      setNetworkNotice({
                        kind: "livekit",
                        message: "Voice audio connection experienced an error — tap Reconnect Call to continue.",
                      });
                    }
                  }}
                  onDisconnected={() => {
                    const wasInCall = callActiveRef.current;
                    setCallActive(false);
                    setRoomReady(false);
                    setLivekitConn(null);
                    setAgentVoiceState("idle");
                    if (!wasInCall) {
                      userEndedCallRef.current = false;
                      return;
                    }
                    capturePostCallSummary();
                    if (!userEndedCallRef.current) {
                      if (latestTranscriptsRef.current.length > 0) {
                        setPreservedTranscripts(latestTranscriptsRef.current);
                        preserveOnNextStartRef.current = true;
                      }
                      setNetworkNotice({
                        kind: "livekit",
                        message: "Voice connection dropped unexpectedly — tap Reconnect Call to continue without losing your transcript.",
                      });
                    } else {
                      baselineRemoteTokenRef.current = overview?.active_session_token ?? sessionToken ?? null;
                      setLiveEvents([]);
                      lastSessionJsonRef.current = "";
                      setSessionDetail(null);
                      setSessionToken(null);
                      setOwnCallSecret(null);
                      setClientLatencies([]);
                      setPatientHint(null);
                      void syncBackend(null, null);
                    }
                    userEndedCallRef.current = false;
                  }}
                  style={{ display: "contents" }}
                >
                  <RoomInstanceBridge onRoomChange={handleRoomInstanceChange} />
                  <RoomAudioRenderer muted={!callActive} />
                  {callerPanel}
                </LiveKitRoom>
              ) : (
                callerPanel
              )}

              <Ledger
                connected={effectiveConnected}
                agentVoiceState={effectiveVoiceState}
                verifiedPatientId={activeVerifiedId}
                verifiedPatientName={activeVerifiedName}
                pendingHandoffCount={pendingHandoffs.length}
                events={mergedEvents}
                appointments={overview?.appointments ?? []}
                doctors={clinicDoctors}
                mobileTab={mobileCallTab}
              />
            </div>

            {sectionView !== "call" && (
              <div key={sectionView} className="secondary-view-wrap">
                <div className="view-header-bar">
                  <button
                    type="button"
                    className="btn subtle"
                    style={{ minHeight: 42 }}
                    onClick={() => navigateById("call")}
                  >
                    <ArrowLeft size={14} aria-hidden="true" /> Back to Voice Desk
                  </button>
                  {callActive && <span className="pill green">Voice call active in background</span>}
                </div>

                {sectionView === "metrics" && (
                  <Suspense
                    fallback={
                      <div className="panel-surface" style={{ padding: 28, display: "flex", alignItems: "center", gap: 10 }}>
                        <Loader size="sm" /> <span style={{ color: "var(--ink-muted)", fontSize: 13 }}>Loading metrics…</span>
                      </div>
                    }
                  >
                    <MetricsPanel
                      sessionDetail={sessionDetail}
                      events={mergedEvents}
                      overview={overview}
                      clientLatencies={clientLatencies}
                    />
                  </Suspense>
                )}

                {sectionView === "patients" && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
                    <section className="panel-surface" aria-labelledby="demo-patients-heading">
                      <div className="panel-header">
                        <div>
                          <h2 id="demo-patients-heading" className="panel-title">
                            <Users size={16} color="#2dd4bf" aria-hidden="true" /> Synthetic Patient Profiles
                          </h2>
                          <div style={{ fontSize: 12.5, color: "var(--ink-muted)", marginTop: 3 }}>
                            Click Copy Phrase on any test patient to supply their registered phone and 4-digit PIN on a call.
                          </div>
                        </div>
                      </div>

                      <div className="patient-grid">
                        {SYNTHETIC_CALLERS.map((p) => {
                          const initials = p.name
                            .split(" ")
                            .map((w) => w[0])
                            .join("")
                            .slice(0, 2);
                          return (
                            <div key={p.id} className="patient-id-card">
                              <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                                <span className="patient-avatar" aria-hidden="true">
                                  {initials}
                                </span>
                                <div style={{ minWidth: 0 }}>
                                  <div style={{ fontWeight: 700, fontSize: 14, color: "var(--ink-primary)" }}>{p.name}</div>
                                  <div className="mono" style={{ fontSize: 11.5, color: "var(--verdigris-400)" }}>
                                    {p.id}
                                  </div>
                                </div>
                              </div>

                              <div
                                style={{
                                  display: "grid",
                                  gridTemplateColumns: "1fr 1fr",
                                  gap: 8,
                                  padding: "8px 10px",
                                  borderRadius: 8,
                                  background: "var(--surface-elevated)",
                                  border: "1px solid var(--line-subtle)",
                                }}
                              >
                                <div>
                                  <div style={{ fontSize: 10.5, color: "var(--ink-muted)" }}>PHONE</div>
                                  <div className="mono" style={{ fontSize: 12.5, color: "var(--ink-primary)" }}>
                                    {p.phone}
                                  </div>
                                </div>
                                <div>
                                  <div style={{ fontSize: 10.5, color: "var(--ink-muted)" }}>4-DIGIT PIN</div>
                                  <div className="mono" style={{ fontSize: 12.5, color: "var(--ink-primary)" }}>
                                    {p.pin}
                                  </div>
                                </div>
                              </div>

                              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                                <span style={{ fontSize: 12, color: "var(--ink-muted)" }}>{p.note}</span>
                                <button
                                  type="button"
                                  className="btn subtle"
                                  style={{ minHeight: 38 }}
                                  onClick={() => copyPatientInfo(p.id, p.phone, p.pin)}
                                  aria-label={`Copy details for ${p.name}`}
                                >
                                  {copiedPatientId === p.id ? <Check size={14} color="#34d399" aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
                                  {copiedPatientId === p.id ? "Copied" : "Copy Phrase"}
                                </button>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </section>

                    <section className="panel-surface" aria-labelledby="clinic-doctors-heading">
                      <div className="panel-header">
                        <div>
                          <h2 id="clinic-doctors-heading" className="panel-title">
                            <Stethoscope size={16} color="#2dd4bf" aria-hidden="true" /> Clinic Doctors &amp; Consultation Fees
                          </h2>
                          <div style={{ fontSize: 12.5, color: "var(--ink-muted)", marginTop: 3 }}>
                            Shop 12, Shanti Residency, Station Road, Vasai West · Verified schedules used by voice reception.
                          </div>
                        </div>
                        <span className="pill green">Mon–Sat · 9:00 AM – 8:00 PM IST</span>
                      </div>

                      <div className="doctor-directory-grid">
                        {clinicDoctors.map((d) => ({
                          id: d.id,
                          name: d.name,
                          specialty: `${d.qualification || d.specialty} · ${d.default_service}`,
                          fee: `Rs. ${d.fee_inr}`,
                          license: d.license_number ? `${d.license_number} (till ${(d.license_valid_until || "2029").slice(0, 4)})` : "Verified License",
                          hours: d.bio_short || d.specialty,
                        })).map((doc) => (
                          <div key={doc.id} className="patient-id-card" style={{ gap: 10 }}>
                            <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 8 }}>
                              <div style={{ minWidth: 0 }}>
                                <div style={{ fontWeight: 700, fontSize: 14, color: "var(--ink-primary)" }}>{doc.name}</div>
                                <div className="mono" style={{ fontSize: 11.5, color: "var(--verdigris-400)", marginTop: 2 }}>
                                  {doc.id} · {doc.license}
                                </div>
                              </div>
                              <span className="pill cyan" style={{ flexShrink: 0 }}>{doc.fee}</span>
                            </div>
                            <div style={{ fontSize: 12.5, color: "var(--ink-secondary)", fontWeight: 500 }}>{doc.specialty}</div>
                            <div style={{ fontSize: 12, color: "var(--ink-muted)", lineHeight: 1.45 }}>{doc.hours}</div>
                          </div>
                        ))}
                      </div>
                    </section>
                  </div>
                )}

                {sectionView === "doctor-admin" && (
                  <Suspense
                    fallback={
                      <div className="panel-surface" style={{ padding: 28, display: "flex", alignItems: "center", gap: 10 }}>
                        <Loader size="sm" /> <span style={{ color: "var(--ink-muted)", fontSize: 13 }}>Loading doctor admin…</span>
                      </div>
                    }
                  >
                    <DoctorAdmin
                      doctors={clinicDoctors}
                      authToken={doctorAuth?.token ?? null}
                      authDoctor={doctorAuth?.doctor ?? null}
                      onAuthSuccess={handleDoctorAuthSuccess}
                      onAuthClear={handleDoctorAuthClear}
                      onOverviewRefresh={handleDoctorOverviewRefresh}
                    />
                  </Suspense>
                )}

                {sectionView === "operator" && (
                  <Suspense
                    fallback={
                      <div className="panel-surface" style={{ padding: 28, display: "flex", alignItems: "center", gap: 10 }}>
                        <Loader size="sm" /> <span style={{ color: "var(--ink-muted)", fontSize: 13 }}>Loading operator console…</span>
                      </div>
                    }
                  >
                    <Operator
                      overview={overview}
                      connected={callActive}
                      events={mergedEvents}
                      onRefresh={() => {
                        void syncBackend();
                      }}
                      onJoinAsOperator={(url, token, roomName) => setOperatorConn({ url, token, roomName })}
                      controlledTab={operatorTab}
                      onTabChange={setOperatorTab}
                      unlocked={operatorUnlocked}
                      onUnlockedChange={setOperatorUnlocked}
                    />
                  </Suspense>
                )}
              </div>
            )}
          </main>
        </div>
      </div>

      {legalTab && (
        <Suspense fallback={null}>
          <LegalModal
            activeTab={legalTab}
            onTabChange={setLegalTab}
            onClose={() => setLegalTab(null)}
          />
        </Suspense>
      )}

      {settingsOpen && (
        <Suspense fallback={null}>
          <SettingsModal
            open={settingsOpen}
            sessionToken={callActive && ownCallSecret ? sessionToken : null}
            callSecret={callActive ? ownCallSecret : null}
            verifiedPatientId={callActive && ownCallSecret ? liveVerified.id : null}
            verifiedPatientName={callActive && ownCallSecret ? activeVerifiedName : null}
            activePhoneHint={patientHint?.phone ?? null}
            onClose={() => setSettingsOpen(false)}
            onPinResetSuccess={(pid, pname) => {
              setPatientHint((prev) => ({
                patientId: pid,
                patientName: pname,
                phone: prev?.phone ?? null,
              }));
            }}
          />
        </Suspense>
      )}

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
