import { useEffect, useMemo, useRef, useState } from "react";
import {
  BarVisualizer,
  useAudioPlayback,
  useConnectionState,
  useMaybeRoomContext,
  useTrackToggle,
  useTranscriptions,
  useVoiceAssistant,
} from "@livekit/components-react";
import { ConnectionState, Participant, RoomEvent, Track, type TranscriptionSegment } from "livekit-client";
import {
  AlertTriangle,
  CalendarCheck2,
  ChevronRight,
  Globe,
  Mic,
  MicOff,
  Phone,
  PhoneOff,
  RefreshCw,
  Send,
  ShieldCheck,
  Volume2,
  Wifi,
  X,
} from "lucide-react";
import type { AppointmentItem, CallEventItem } from "../App.tsx";
import {
  classifyMediaError,
  getInsecureContextIssue,
  preflightMicrophone,
  unlockWebAudio,
  VOICE_AUDIO_CAPTURE_OPTIONS,
  type MediaIssue,
} from "../lib/media.ts";
import { cn } from "../lib/utils.ts";
import { AcousticStageIllustration } from "./ui/BrandMark.tsx";
import { TextMarquee } from "./ui/text-marquee.tsx";
import { ThinkingPill } from "./ui/thinking-pill.tsx";
import { VoiceAurora } from "./ui/VoiceAurora.tsx";

export interface TranscriptEntry {
  key: string;
  speaker: "caller" | "agent";
  text: string;
  timestampMs: number;
  timeLabel: string;
  isFinal: boolean;
}

export interface CallEndedSummaryData {
  events: CallEventItem[];
  appointments: AppointmentItem[];
  patientName: string | null;
}

interface CallerProps {
  connected: boolean;
  startingCall?: boolean;
  roomName: string | null;
  verifiedPatientId: string | null;
  verifiedPatientName?: string | null;
  callError: string | null;
  mediaIssue: MediaIssue | null;
  preservedTranscripts: TranscriptEntry[];
  callEndedSummary?: CallEndedSummaryData | null;
  onDismissCallSummary?: () => void;
  onStartCall: () => void;
  onRetryMic: () => void;
  onMediaIssue: (issue: MediaIssue | null) => void;
  onSnapshotTranscripts: (entries: TranscriptEntry[]) => void;
  onEndCall: () => void;
  onLatencySample: (ms: number) => void;
  onDataEvent: (ev: CallEventItem) => void;
  onAgentStateChange?: (state: string) => void;
  polledEvents: CallEventItem[];
  mobileHidden?: boolean;
  mobileStatusSummary?: { label: string; toneClass: string } | null;
  onOpenMobileProof?: () => void;
}

export const SYNTHETIC_CALLERS = [
  { id: "PAT-101", name: "Aarav Kulkarni", phone: "9820111222", pin: "1234", note: "Has APT-1001" },
  { id: "PAT-102", name: "Sneha Patil", phone: "9820333444", pin: "5678", note: "Has APT-1002" },
  { id: "PAT-103", name: "Vikram Joshi", phone: "9820555666", pin: "9999", note: "No active booking" },
];

const IDLE_OBSIDIAN_TEAL = ["#05131a", "#092a36", "#0e4f5c", "#0f766e", "#093142", "#061822"];
const COOL_PALETTE = ["#0b5f8a", "#139fb8", "#2f7cf2", "#5a4cf0", "#3b1fa8"];
const COOL_TEAL_INDIGO = ["#0d9488", "#0284c7", "#2563eb", "#4f46e5", "#0f766e"];
const WARM_PALETTE = ["#c2410c", "#ea580c", "#f59e0b", "#fb7185", "#be123c"];
const RECOVERY_GOLD_PALETTE = ["#78350f", "#d97706", "#f59e0b", "#fbbf24", "#d97706", "#92400e"];
const EMERALD_PALETTE = ["#064e3b", "#047857", "#10b981", "#34d399", "#059669", "#065f46"];

interface PillViewState {
  label: string;
  colors?: string[];
  speed: number;
  active: boolean;
  dots: boolean;
  shimmer: boolean;
  ariaLabel: string;
}

function normalizeTranscriptText(text: string): string {
  return text.toLowerCase().replace(/[^a-z0-9\u0900-\u097f]+/g, " ").trim();
}

function formatTimeLabel(ms: number): string {
  if (!Number.isFinite(ms)) return "";
  const d = new Date(ms);
  return d.toTimeString().slice(0, 8);
}

function parseIsoMs(tsIso: string): number {
  const parsed = Date.parse(tsIso);
  return Number.isFinite(parsed) ? parsed : Date.now();
}

function derivePillState(
  agentState: string,
  events: CallEventItem[],
  hasAudioTrack: boolean,
  isReconnecting = false,
): PillViewState {
  if (isReconnecting) {
    return {
      label: "Reconnecting",
      colors: RECOVERY_GOLD_PALETTE,
      speed: 1.8,
      active: true,
      dots: true,
      shimmer: true,
      ariaLabel: "Reconnecting voice call",
    };
  }

  const maxTurnId = events.reduce((max, ev) => (ev.turn_id > max ? ev.turn_id : max), -1);
  const turnEvents = maxTurnId >= 0 ? events.filter((ev) => ev.turn_id === maxTurnId) : [];

  // HARD RULE: Never show "Booking verified" unless current turn has a db_verified === true receipt.
  const hasTurnDbReceipt = turnEvents.some((ev) => {
    if (ev.event_type === "tool_result") {
      const toolName = String(ev.payload?.tool ?? "");
      const out = (ev.payload?.output ?? {}) as Record<string, unknown>;
      return (
        out.db_verified === true &&
        (toolName === "book_appointment" ||
          toolName === "reschedule_appointment" ||
          toolName === "cancel_appointment" ||
          toolName === "get_operation_status" ||
          out.committed === true ||
          out.operation === "book" ||
          out.operation === "reschedule" ||
          out.operation === "cancel")
      );
    }
    return (
      (ev.event_type === "db_verified" || ev.event_type === "reconciled") &&
      ev.payload?.db_verified === true
    );
  });

  if (
    agentState === "connecting" ||
    agentState === "initializing" ||
    (!hasAudioTrack && agentState !== "listening" && agentState !== "thinking" && agentState !== "speaking")
  ) {
    return {
      label: "Connecting",
      colors: COOL_PALETTE,
      speed: 0.9,
      active: true,
      dots: true,
      shimmer: true,
      ariaLabel: "Connecting voice call",
    };
  }

  if (agentState === "listening") {
    return {
      label: "Listening",
      colors: COOL_PALETTE,
      speed: 0.9,
      active: true,
      dots: true,
      shimmer: true,
      ariaLabel: "VeriDesk is listening",
    };
  }

  if (hasTurnDbReceipt) {
    return {
      label: "Booking verified",
      colors: EMERALD_PALETTE,
      speed: 0.4,
      active: true,
      dots: false,
      shimmer: true,
      ariaLabel: "Booking verified in clinic records",
    };
  }

  const stateChanges = turnEvents.filter((ev) => ev.event_type === "state_change");
  const latestStateChange = stateChanges.length ? stateChanges[stateChanges.length - 1] : null;
  const toolResults = turnEvents.filter((ev) => ev.event_type === "tool_result");
  const latestToolEv = toolResults.length ? toolResults[toolResults.length - 1] : null;
  const latestToolOutput = (latestToolEv?.payload?.output ?? {}) as Record<string, unknown>;
  const latestEvent = turnEvents.length ? turnEvents[turnEvents.length - 1] : null;

  const hasSlotTaken =
    latestToolOutput.error === "SLOT_TAKEN" ||
    latestStateChange?.payload?.error === "SLOT_TAKEN" ||
    latestEvent?.event_type === "slot_conflict";

  const hasEscalationOrError =
    latestEvent?.event_type === "escalation_needed" ||
    latestEvent?.event_type === "llm_error" ||
    (latestEvent?.event_type === "llm_timeout" && latestEvent.payload?.giving_up === true);

  const hasTimeoutOrUnknown =
    latestStateChange?.payload?.state === "UNKNOWN" ||
    latestToolOutput.error === "TIMEOUT_UNKNOWN" ||
    latestEvent?.event_type === "timeout_unknown" ||
    latestEvent?.event_type === "llm_timeout";

  if (hasSlotTaken) {
    return {
      label: "Finding alternatives",
      colors: RECOVERY_GOLD_PALETTE,
      speed: 1.8,
      active: true,
      dots: true,
      shimmer: true,
      ariaLabel: "Finding alternative slots",
    };
  }

  if (hasEscalationOrError) {
    return {
      label: "Reconnecting",
      colors: RECOVERY_GOLD_PALETTE,
      speed: 1.8,
      active: true,
      dots: true,
      shimmer: true,
      ariaLabel: "Recovering connection and escalating cleanly",
    };
  }

  if (hasTimeoutOrUnknown) {
    return {
      label: "Verifying status",
      colors: RECOVERY_GOLD_PALETTE,
      speed: 1.8,
      active: true,
      dots: true,
      shimmer: true,
      ariaLabel: "Verifying saved status",
    };
  }

  if (agentState === "thinking") {
    const toolName = String(latestToolEv?.payload?.tool ?? "");
    if (toolName === "list_available_slots") {
      return {
        label: "Searching slots",
        colors: COOL_TEAL_INDIGO,
        speed: 1.6,
        active: true,
        dots: true,
        shimmer: true,
        ariaLabel: "Searching available slots",
      };
    }
    if (toolName === "search_business_facts") {
      return {
        label: "Checking clinic info",
        colors: COOL_TEAL_INDIGO,
        speed: 1.6,
        active: true,
        dots: true,
        shimmer: true,
        ariaLabel: "Checking clinic information",
      };
    }
    if (toolName === "book_appointment") {
      return {
        label: "Booking appointment",
        colors: WARM_PALETTE,
        speed: 1.3,
        active: true,
        dots: true,
        shimmer: true,
        ariaLabel: "Booking appointment",
      };
    }
    if (toolName === "reschedule_appointment") {
      return {
        label: "Updating booking",
        colors: WARM_PALETTE,
        speed: 1.3,
        active: true,
        dots: true,
        shimmer: true,
        ariaLabel: "Updating booking",
      };
    }
    if (toolName === "cancel_appointment") {
      return {
        label: "Cancelling",
        colors: WARM_PALETTE,
        speed: 1.3,
        active: true,
        dots: true,
        shimmer: true,
        ariaLabel: "Cancelling appointment",
      };
    }
    if (toolName === "get_operation_status") {
      return {
        label: "Verifying status",
        colors: RECOVERY_GOLD_PALETTE,
        speed: 1.8,
        active: true,
        dots: true,
        shimmer: true,
        ariaLabel: "Verifying booking status",
      };
    }
    return {
      label: "Understanding",
      speed: 1.2,
      active: true,
      dots: true,
      shimmer: true,
      ariaLabel: "Understanding your request",
    };
  }

  return {
    label: "Speaking",
    colors: COOL_PALETTE,
    speed: 0.85,
    active: true,
    dots: false,
    shimmer: true,
    ariaLabel: "VeriDesk is speaking",
  };
}

const MULTILINGUAL_LABELS = ["English", "हिन्दी (Hindi)", "Hinglish", "मराठी (Marathi)"];

function LanguageMarqueeRow() {
  return (
    <div className="voice-language-row">
      <div
        className="lang-marquee-chip"
        aria-label="Supported languages: English, Hindi, Hinglish, Marathi"
      >
        <TextMarquee
          speed={1.4}
          itemHeight={32}
          height={32}
          prefix={<Globe size={13} color="#2dd4bf" aria-hidden="true" />}
          suffix={
            <span style={{ fontSize: 11.5, fontWeight: 500, color: "var(--ink-muted)", lineHeight: 1.2 }}>
              Supported
            </span>
          }
        >
          {MULTILINGUAL_LABELS.map((lang) => (
            <span
              key={lang}
              style={{
                fontSize: 13,
                fontWeight: 600,
                color: "var(--ink-primary)",
                letterSpacing: "0.005em",
                lineHeight: 1.35,
              }}
            >
              {lang}
            </span>
          ))}
        </TextMarquee>
      </div>
      <span className="lang-marquee-caption">Auto-detects spoken language &amp; accents</span>
    </div>
  );
}

function MediaIssueBanner({
  issue,
  onRetry,
  retrying = false,
}: {
  issue: MediaIssue;
  onRetry?: () => void;
  retrying?: boolean;
}) {
  const isInsecure = issue.kind === "insecure";
  return (
    <div
      className={`media-recovery-card ${isInsecure ? "amber" : "red"}`}
      role="alert"
      aria-live="assertive"
    >
      <div style={{ display: "flex", alignItems: "flex-start", gap: 10, minWidth: 0, flex: "1 1 220px" }}>
        <span style={{ flexShrink: 0, marginTop: 2 }} aria-hidden="true">
          {isInsecure ? (
            <AlertTriangle size={16} color="#fbbf24" />
          ) : (
            <MicOff size={16} color="#f87171" />
          )}
        </span>
        <div style={{ minWidth: 0 }}>
          <div style={{ fontWeight: 700, fontSize: 13.5, color: isInsecure ? "#fde68a" : "#fecaca" }}>
            {issue.title}
          </div>
          <div style={{ fontSize: 12.5, color: "var(--ink-primary)", marginTop: 3, lineHeight: 1.45 }}>
            {issue.message}
          </div>
        </div>
      </div>
      {issue.canRetry && onRetry && (
        <button
          type="button"
          className="btn primary"
          onClick={onRetry}
          disabled={retrying}
          aria-label="Retry Mic"
          style={{ minHeight: 44, flexShrink: 0 }}
        >
          <RefreshCw size={14} aria-hidden="true" />
          {retrying ? "Checking…" : "Retry Mic"}
        </button>
      )}
    </div>
  );
}

function MobileStatusStrip({
  summary,
  onOpen,
}: {
  summary?: { label: string; toneClass: string } | null;
  onOpen?: () => void;
}) {
  if (!summary || !onOpen) return null;
  return (
    <button
      type="button"
      className={cn("mobile-status-strip", summary.toneClass)}
      onClick={onOpen}
      aria-label={`Status: ${summary.label}. Tap to open Action History`}
    >
      <span style={{ display: "inline-flex", alignItems: "center", gap: 8, minWidth: 0 }}>
        <span
          aria-hidden="true"
          style={{
            width: 7,
            height: 7,
            borderRadius: "50%",
            flexShrink: 0,
            background:
              summary.toneClass === "green"
                ? "#34d399"
                : summary.toneClass === "amber"
                  ? "#fbbf24"
                  : summary.toneClass === "blue"
                    ? "#38bdf8"
                    : "var(--verdigris-400)",
          }}
        />
        <span
          style={{
            overflow: "hidden",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
            fontWeight: 600,
          }}
        >
          {summary.label}
        </span>
      </span>
      <span
        style={{
          display: "inline-flex",
          alignItems: "center",
          gap: 3,
          color: "var(--verdigris-400)",
          fontSize: 11.5,
          fontWeight: 600,
          flexShrink: 0,
        }}
      >
        Action History <ChevronRight size={13} aria-hidden="true" />
      </span>
    </button>
  );
}

interface SummaryActionLine {
  key: string;
  label: string;
  bookingRef: string;
  doctor: string;
  slotText: string;
  isBloodPanel: boolean;
}

function CallSummaryCard({
  summary,
  onDismiss,
}: {
  summary: CallEndedSummaryData;
  onDismiss?: () => void;
}) {
  const items: SummaryActionLine[] = [];
  const seenRefs = new Set<string>();

  for (const ev of summary.events) {
    let payload: Record<string, unknown> | null = null;
    let label = "Updated";
    if (ev.event_type === "tool_result") {
      const tool = String(ev.payload?.tool ?? "");
      const out = (ev.payload?.output ?? {}) as Record<string, unknown>;
      if (tool === "create_handoff_ticket" && out.ticket_id) {
        const tid = String(out.ticket_id);
        if (!seenRefs.has(tid)) {
          seenRefs.add(tid);
          items.push({
            key: `sum-${ev.id}-${tid}`,
            label: out.waitlist_logged ? "Priority Waitlist" : "Callback Ticket",
            bookingRef: tid,
            doctor: String(out.preferred_doctor ?? "Apex Care Desk"),
            slotText: String(out.message ?? "Coordinator callback logged"),
            isBloodPanel: false,
          });
        }
        continue;
      }
      if (out.db_verified === true) {
        payload = out;
        label =
          tool === "cancel_appointment"
            ? "Cancelled"
            : tool === "reschedule_appointment"
              ? "Rescheduled"
              : "Booked";
      }
    } else if ((ev.event_type === "db_verified" || ev.event_type === "reconciled") && ev.payload?.db_verified === true) {
      payload = ev.payload;
      const op = String(ev.payload.operation ?? "book");
      label = op === "cancel" ? "Cancelled" : op === "reschedule" ? "Rescheduled" : "Booked";
    }
    if (!payload) continue;
    const refId = String(payload.booking_id ?? "");
    if (!refId || seenRefs.has(refId)) continue;
    seenRefs.add(refId);

    const matchingApt = summary.appointments.find((a) => a.id === refId);
    const serviceType = String(payload.service_type ?? matchingApt?.service_type ?? "");
    const doctor = String(payload.doctor_name ?? matchingApt?.doctor_name ?? "Clinic Doctor");
    const dateLabel = String(payload.date_label ?? matchingApt?.date_label ?? "");
    const timeLabel = String(payload.time_label ?? matchingApt?.time_label ?? "");
    items.push({
      key: `sum-${ev.id}-${refId}`,
      label,
      bookingRef: refId,
      doctor,
      slotText: dateLabel || timeLabel ? `${dateLabel}${dateLabel && timeLabel ? " · " : ""}${timeLabel}` : serviceType,
      isBloodPanel: serviceType.toLowerCase().includes("blood"),
    });
  }

  if (items.length === 0) return null;
  const needsFastingPrep = items.some((it) => it.isBloodPanel);

  return (
    <div className="call-summary-card" role="region" aria-label="Call summary and visit preparation">
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
          <CalendarCheck2 size={15} color="#34d399" style={{ flexShrink: 0 }} aria-hidden="true" />
          <strong style={{ fontSize: 13, color: "var(--ink-primary)" }}>
            Call Summary{summary.patientName ? ` · ${summary.patientName}` : ""}
          </strong>
        </div>
        {onDismiss && (
          <button
            type="button"
            className="btn subtle"
            onClick={onDismiss}
            aria-label="Dismiss call summary"
            style={{ width: 28, height: 28, minHeight: 28, padding: 0, borderRadius: 8 }}
          >
            <X size={14} aria-hidden="true" />
          </button>
        )}
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        {items.slice(-3).map((item) => (
          <div
            key={item.key}
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 10,
              fontSize: 12.5,
              flexWrap: "wrap",
            }}
          >
            <span style={{ color: "var(--ink-primary)", fontWeight: 550 }}>
              <span className="mono" style={{ color: "var(--verdigris-400)", marginRight: 6 }}>
                {item.bookingRef}
              </span>
              {item.doctor}
            </span>
            <span className="tabular" style={{ color: "var(--ink-secondary)", fontSize: 12 }}>
              {item.label}
              {item.slotText ? ` · ${item.slotText}` : ""}
            </span>
          </div>
        ))}
      </div>

      <div style={{ fontSize: 12, color: "var(--ink-muted)", lineHeight: 1.45 }}>
        {needsFastingPrep
          ? "Prep tip: Please arrive 10 minutes early, carry prior reports, and fast 10–12 hours (plain water allowed; avoid tea/coffee/milk) before a fasting blood panel."
          : "Prep tip: Please arrive 10 minutes early and carry any previous reports or prescriptions."}
      </div>
    </div>
  );
}

function TranscriptFeed({
  entries,
  emptyTitle,
  emptySubtitle,
  boxRef,
  endRef,
}: {
  entries: TranscriptEntry[];
  emptyTitle: string;
  emptySubtitle: string;
  boxRef?: React.RefObject<HTMLDivElement>;
  endRef: React.RefObject<HTMLDivElement>;
}) {
  return (
    <div
      ref={boxRef}
      className="transcript-stream"
      role="log"
      aria-live="polite"
      aria-label="Live conversation transcript"
    >
      {entries.length === 0 ? (
        <div className="transcript-empty-stage">
          <AcousticStageIllustration />
          <div style={{ fontWeight: 650, fontSize: 14.5, color: "var(--ink-primary)" }}>{emptyTitle}</div>
          <div style={{ fontSize: 13, color: "var(--ink-muted)", lineHeight: 1.5 }}>{emptySubtitle}</div>
        </div>
      ) : (
        entries.map((entry) => (
          <div
            key={entry.key}
            className={`msg-row ${entry.speaker === "caller" ? "caller" : "agent"}${entry.isFinal ? "" : " streaming"}`}
          >
            <div className="msg-meta">
              <span className={`msg-author ${entry.speaker === "agent" ? "agent" : "caller"}`}>
                {entry.speaker === "agent" ? "VeriDesk" : "You"}
              </span>
              <span className="msg-time">
                {!entry.isFinal ? "Live… · " : ""}
                {entry.timeLabel}
              </span>
            </div>
            <div className="msg-body">
              {entry.text}
              {!entry.isFinal && <span className="vd-stream-cursor" aria-hidden="true" />}
            </div>
          </div>
        ))
      )}
      <div ref={endRef} aria-hidden="true" style={{ height: 1, flexShrink: 0 }} />
    </div>
  );
}

export function Caller(props: CallerProps) {
  const [isMobile, setIsMobile] = useState(() => (typeof window !== "undefined" ? window.innerWidth < 768 : false));
  const simBoxRef = useRef<HTMLDivElement>(null);
  const simEndRef = useRef<HTMLDivElement>(null);
  const prevSimSigRef = useRef<string>("");

  useEffect(() => {
    const onResize = () => setIsMobile(window.innerWidth < 768);
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  // Proactively warn about non-HTTPS LAN access or pre-blocked browser mic permission on mount.
  useEffect(() => {
    const insecure = getInsecureContextIssue();
    if (insecure) {
      props.onMediaIssue(insecure);
      return;
    }

    let cancelled = false;
    let permStatus: PermissionStatus | null = null;
    const handlePermChange = () => {
      if (cancelled || !permStatus) return;
      if (permStatus.state === "denied") {
        props.onMediaIssue(classifyMediaError({ name: "PermissionDeniedError" }));
      } else if (permStatus.state === "granted") {
        props.onMediaIssue(null);
      }
    };

    if (typeof navigator !== "undefined" && navigator.permissions?.query) {
      navigator.permissions
        .query({ name: "microphone" as PermissionName })
        .then((status) => {
          if (cancelled) return;
          permStatus = status;
          handlePermChange();
          status.addEventListener?.("change", handlePermChange);
        })
        .catch(() => {
          // Safari iOS / restricted webviews may reject permissions.query("microphone"); handled cleanly on Start tap.
        });
    }

    return () => {
      cancelled = true;
      permStatus?.removeEventListener?.("change", handlePermChange);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const simTranscripts = useMemo<TranscriptEntry[]>(() => {
    const merged: TranscriptEntry[] = [...props.preservedTranscripts];
    const seenNorms = new Set(merged.map((m) => `${m.speaker}:${normalizeTranscriptText(m.text)}`));

    for (const ev of props.polledEvents) {
      if (ev.event_type !== "transcript") continue;
      const text = String(ev.payload?.text ?? "").trim();
      if (!text) continue;
      const speaker: "caller" | "agent" = ev.payload?.role === "assistant" ? "agent" : "caller";
      const normKey = `${speaker}:${normalizeTranscriptText(text)}`;
      if (seenNorms.has(normKey)) continue;
      seenNorms.add(normKey);
      const ts = parseIsoMs(ev.ts_iso);
      merged.push({
        key: `sim-ev-${ev.id}-${ev.turn_id}`,
        speaker,
        text,
        timestampMs: ts,
        timeLabel: ev.ts_iso?.slice(11, 19) || formatTimeLabel(ts),
        isFinal: true,
      });
    }

    return merged.sort((a, b) => a.timestampMs - b.timestampMs);
  }, [props.polledEvents, props.preservedTranscripts]);

  useEffect(() => {
    if (props.connected) return;
    const box = simBoxRef.current;
    const last = simTranscripts[simTranscripts.length - 1];
    const sig = `${simTranscripts.length}:${last?.key ?? ""}:${last?.text.length ?? 0}`;
    if (sig !== prevSimSigRef.current) {
      if (box) {
        box.scrollTop = box.scrollHeight;
      } else if (simEndRef.current) {
        const reduced = typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        simEndRef.current.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "end" });
      }
      prevSimSigRef.current = sig;
    }
  }, [simTranscripts, props.connected]);

  if (!props.connected) {
    const hasEvents = props.polledEvents.length > 0;
    const maxTurnId = props.polledEvents.reduce((m, ev) => (ev.turn_id > m ? ev.turn_id : m), -1);
    const turnEvs = props.polledEvents.filter((ev) => ev.turn_id === maxTurnId);
    const stateEvs = turnEvs.filter((ev) => ev.event_type === "state_change");
    const rawSimState = stateEvs.length ? String(stateEvs[stateEvs.length - 1].payload?.state ?? "") : "";
    const simAgentState =
      rawSimState === "LISTENING"
        ? "listening"
        : rawSimState === "THINKING" || rawSimState === "LISTENING_DONE" || rawSimState === "UNKNOWN"
          ? "thinking"
          : rawSimState === "IDLE"
            ? "idle"
            : "speaking";

    const simPillState: PillViewState = props.startingCall
      ? {
          label: "Connecting",
          colors: COOL_PALETTE,
          speed: 0.9,
          active: true,
          dots: true,
          shimmer: true,
          ariaLabel: "Starting voice call",
        }
      : hasEvents && simAgentState !== "idle"
        ? derivePillState(simAgentState, props.polledEvents, true)
        : {
            label: "Ready",
            colors: IDLE_OBSIDIAN_TEAL,
            speed: 0.35,
            active: true,
            dots: false,
            shimmer: false,
            ariaLabel: "VeriDesk ready",
          };

    const startBlockedByInsecure = props.mediaIssue?.kind === "insecure";
    const startButtonLabel = props.startingCall
      ? "Connecting…"
      : props.preservedTranscripts.length > 0
        ? "Reconnect Call"
        : "Start Voice Call";
    const telemetryPulseKey = hasEvents ? `${props.polledEvents.length}:${rawSimState}` : "";

    return (
      <section
        className={cn("surface-module voice-module", props.mobileHidden && "mobile-hidden-pane")}
        aria-labelledby="caller-heading"
      >
        <div className="voice-head-band">
          <div className="voice-head-top">
            <div className="voice-clinic-block">
              <h2 id="caller-heading" className="voice-stage-title">
                Apex Care Clinic
              </h2>
              <div className="voice-stage-sub">
                {props.verifiedPatientId ? (
                  <span className="verified-inline-tag">
                    <ShieldCheck size={13} aria-hidden="true" />
                    Verified: {props.verifiedPatientName ?? props.verifiedPatientId}
                  </span>
                ) : (
                  <span>{hasEvents ? "Zero-token sync active" : "Voice Reception · Vasai West"}</span>
                )}
              </div>
            </div>

            <div className="voice-head-pill">
              <ThinkingPill
                width={isMobile ? 154 : 212}
                height={isMobile ? 34 : 38}
                label={simPillState.label}
                colors={simPillState.colors}
                speed={simPillState.speed}
                active={simPillState.active}
                dots={simPillState.dots}
                shimmer={simPillState.shimmer}
                energy={hasEvents && simAgentState !== "idle" ? 0.38 : 0}
                aria-label={simPillState.ariaLabel}
              />
            </div>
          </div>

          <LanguageMarqueeRow />
        </div>

        {!props.verifiedPatientId && (
          <div className="voice-new-patient-hint">
            New patient? Just share your phone number on the call to set your 4-digit PIN.
          </div>
        )}

        <MobileStatusStrip summary={props.mobileStatusSummary} onOpen={props.onOpenMobileProof} />

        {props.mediaIssue && (
          <MediaIssueBanner
            issue={props.mediaIssue}
            onRetry={props.onRetryMic}
            retrying={Boolean(props.startingCall)}
          />
        )}

        {props.callError && (
          <div className="media-recovery-card red" role="alert">
            <div style={{ fontSize: 13, color: "#fecaca" }}>{props.callError}</div>
          </div>
        )}

        {props.callEndedSummary && (
          <CallSummaryCard summary={props.callEndedSummary} onDismiss={props.onDismissCallSummary} />
        )}

        <TranscriptFeed
          entries={simTranscripts}
          emptyTitle="Ready for your voice call"
          emptySubtitle="Tap Start Voice Call below to speak in English, Hindi, Hinglish, or Marathi. Verified booking details appear live alongside your conversation."
          boxRef={simBoxRef}
          endRef={simEndRef}
        />

        <VoiceAurora
          active={hasEvents && simAgentState !== "idle"}
          voiceState={simAgentState}
          telemetryPulseKey={telemetryPulseKey}
        />

        <div className="voice-bottom-dock" role="region" aria-label="Voice call controls">
          <button
            type="button"
            className="btn primary voice-primary-cta"
            onClick={props.onStartCall}
            disabled={props.startingCall || startBlockedByInsecure}
            aria-label={startButtonLabel}
          >
            <Phone size={18} aria-hidden="true" /> {startButtonLabel}
          </button>
        </div>
      </section>
    );
  }

  return <ConnectedCaller {...props} isMobile={isMobile} />;
}

function ConnectedCaller({
  verifiedPatientId,
  verifiedPatientName,
  mediaIssue,
  preservedTranscripts,
  onMediaIssue,
  onSnapshotTranscripts,
  onEndCall,
  onLatencySample,
  onDataEvent,
  onAgentStateChange,
  polledEvents,
  mobileHidden,
  mobileStatusSummary,
  onOpenMobileProof,
  isMobile,
}: CallerProps & { isMobile: boolean }) {
  const room = useMaybeRoomContext();
  const connectionState = useConnectionState(room);
  const { state, audioTrack } = useVoiceAssistant();
  const transcriptions = useTranscriptions();
  const { canPlayAudio, startAudio } = useAudioPlayback(room);
  const [retryingMic, setRetryingMic] = useState(false);

  const micToggle = useTrackToggle({
    source: Track.Source.Microphone,
    captureOptions: VOICE_AUDIO_CAPTURE_OPTIONS,
    onDeviceError: (err) => {
      onMediaIssue(classifyMediaError(err));
    },
  });
  const [textInput, setTextInput] = useState("");
  const [localTyped, setLocalTyped] = useState<Array<{ key: string; text: string; timestampMs: number }>>([]);
  const [liveSegments, setLiveSegments] = useState<
    Record<string, { id: string; speaker: "caller" | "agent"; text: string; isFinal: boolean; timestampMs: number }>
  >({});
  const [localMicStreamTrack, setLocalMicStreamTrack] = useState<MediaStreamTrack | null>(null);
  const [audioEnergy, setAudioEnergy] = useState(0);
  const [seedTranscripts] = useState<TranscriptEntry[]>(() => preservedTranscripts);

  const transcriptBoxRef = useRef<HTMLDivElement>(null);
  const transcriptEndRef = useRef<HTMLDivElement>(null);
  const segTimestampsRef = useRef<Map<string, number>>(new Map());
  const prevStateRef = useRef<string>(state);
  const turnEndAtRef = useRef<number | null>(null);
  const prevEntriesLenRef = useRef<number>(0);
  const prevScrollSigRef = useRef<string>("");

  const isReconnecting =
    connectionState === ConnectionState.Reconnecting ||
    connectionState === ConnectionState.SignalReconnecting;

  useEffect(() => {
    if (!room || connectionState !== ConnectionState.Connected) return;
    void room.startAudio().catch(() => {
      // Autoplay blocked -> !canPlayAudio renders the 1-tap unmute banner
    });
  }, [room, connectionState, audioTrack]);

  useEffect(() => {
    if (!room) return;
    const onData = (payload: Uint8Array, _p: unknown, _kind: unknown, topic?: string) => {
      if (topic !== "veridesk.telemetry") return;
      try {
        const parsed = JSON.parse(new TextDecoder().decode(payload)) as CallEventItem;
        onDataEvent(parsed);
      } catch {
        // ignore malformed packet
      }
    };
    const onDevicesErr = (err: Error) => {
      onMediaIssue(classifyMediaError(err));
    };
    const onTranscription = (segments: TranscriptionSegment[], participant?: Participant) => {
      if (!segments.length) return;
      const identity = String(participant?.identity ?? "").toLowerCase();
      const isAgent =
        identity.includes("agent") ||
        identity.includes("concierge") ||
        (participant ? !participant.isLocal : false);
      const speaker: "caller" | "agent" = isAgent ? "agent" : "caller";

      setLiveSegments((prev) => {
        let changed = false;
        const next = { ...prev };
        for (const seg of segments) {
          const text = seg.text;
          if (!text || !text.trim()) continue;
          const existing = next[seg.id];
          const ts =
            existing?.timestampMs ??
            segTimestampsRef.current.get(seg.id) ??
            (seg.firstReceivedTime || Date.now());
          segTimestampsRef.current.set(seg.id, ts);
          const isFinal = Boolean(seg.final);
          if (!existing || existing.text !== text || existing.isFinal !== isFinal) {
            next[seg.id] = {
              id: seg.id,
              speaker,
              text,
              isFinal,
              timestampMs: ts,
            };
            changed = true;
          }
        }
        return changed ? next : prev;
      });
    };
    const syncLocalMicTrack = () => {
      const pub = room.localParticipant.getTrackPublication(Track.Source.Microphone);
      const mediaTrack = pub?.track?.mediaStreamTrack ?? null;
      setLocalMicStreamTrack(mediaTrack && mediaTrack.readyState === "live" ? mediaTrack : null);
    };

    syncLocalMicTrack();
    room.on(RoomEvent.DataReceived, onData);
    room.on(RoomEvent.MediaDevicesError, onDevicesErr);
    room.on(RoomEvent.TranscriptionReceived, onTranscription);
    room.on(RoomEvent.LocalTrackPublished, syncLocalMicTrack);
    room.on(RoomEvent.LocalTrackUnpublished, syncLocalMicTrack);
    return () => {
      room.off(RoomEvent.DataReceived, onData);
      room.off(RoomEvent.MediaDevicesError, onDevicesErr);
      room.off(RoomEvent.TranscriptionReceived, onTranscription);
      room.off(RoomEvent.LocalTrackPublished, syncLocalMicTrack);
      room.off(RoomEvent.LocalTrackUnpublished, syncLocalMicTrack);
    };
  }, [room, onDataEvent, onMediaIssue]);

  useEffect(() => {
    const reportedState = isReconnecting ? "reconnecting" : state;
    onAgentStateChange?.(reportedState);
    const prev = prevStateRef.current;
    if (prev === "listening" && state === "thinking") {
      turnEndAtRef.current = performance.now();
    } else if (prev === "thinking" && state === "speaking" && turnEndAtRef.current !== null) {
      const elapsed = Math.round(performance.now() - turnEndAtRef.current);
      if (elapsed > 20 && elapsed < 30000) {
        onLatencySample(elapsed);
      }
      turnEndAtRef.current = null;
    }
    prevStateRef.current = state;
  }, [state, isReconnecting, onLatencySample, onAgentStateChange]);

  const handleUnlockAudio = async () => {
    unlockWebAudio();
    try {
      await startAudio();
    } catch {
      await room?.startAudio().catch(() => {});
    }
  };

  const handleInCallRetryMic = async () => {
    setRetryingMic(true);
    try {
      const issue = await preflightMicrophone();
      if (issue) {
        onMediaIssue(issue);
        return;
      }
      await micToggle.toggle(true, VOICE_AUDIO_CAPTURE_OPTIONS);
      onMediaIssue(null);
    } catch (err) {
      onMediaIssue(classifyMediaError(err));
    } finally {
      setRetryingMic(false);
    }
  };

  const handleMicButtonClick = async () => {
    unlockWebAudio();
    try {
      await micToggle.toggle(undefined, VOICE_AUDIO_CAPTURE_OPTIONS);
      if (!micToggle.enabled) {
        onMediaIssue(null);
      }
    } catch (err) {
      onMediaIssue(classifyMediaError(err));
    }
  };

  const sendTextTurn = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = textInput.trim();
    if (!trimmed || !room) return;
    unlockWebAudio();
    const now = Date.now();
    setLocalTyped((prev) => [...prev, { key: `local-${now}-${prev.length}`, text: trimmed, timestampMs: now }]);
    turnEndAtRef.current = performance.now();
    setTextInput("");
    try {
      await room.localParticipant.sendText(trimmed, { topic: "lk.chat" });
    } catch {
      // Ignore send errors if room is disconnecting
    }
  };

  const transcriptEntries = useMemo<TranscriptEntry[]>(() => {
    const streamMap = new Map<string, TranscriptEntry>();

    for (const seg of Object.values(liveSegments)) {
      const trimmed = seg.text.trim();
      if (!trimmed) continue;
      streamMap.set(seg.id, {
        key: `stream-${seg.id}`,
        speaker: seg.speaker,
        text: trimmed,
        timestampMs: seg.timestampMs,
        timeLabel: formatTimeLabel(seg.timestampMs),
        isFinal: seg.isFinal,
      });
    }

    for (const seg of transcriptions) {
      const text = seg.text.trim();
      if (!text) continue;
      const attrs = seg.streamInfo.attributes ?? {};
      const segKey = attrs["lk.segment_id"] || seg.streamInfo.id;
      const isAgent =
        seg.participantInfo.identity.includes("agent") || seg.participantInfo.identity.includes("concierge");
      const speaker: "caller" | "agent" = isAgent ? "agent" : "caller";
      const isFinal = attrs["lk.transcription_final"] !== "false";

      const existing = streamMap.get(segKey);
      let ts = existing?.timestampMs ?? segTimestampsRef.current.get(segKey);
      if (ts === undefined) {
        ts = seg.streamInfo.timestamp || Date.now();
        segTimestampsRef.current.set(segKey, ts);
      }

      if (existing && existing.isFinal && !isFinal) {
        continue;
      }

      streamMap.set(segKey, {
        key: `stream-${segKey}`,
        speaker,
        text: existing && !isFinal && existing.text.length > text.length ? existing.text : text,
        timestampMs: ts,
        timeLabel: formatTimeLabel(ts),
        isFinal: Boolean(isFinal || existing?.isFinal),
      });
    }

    const merged: TranscriptEntry[] = [...seedTranscripts, ...Array.from(streamMap.values())];
    const consumedIndices = new Set<number>();

    const hasStreamMatch = (speaker: "caller" | "agent", normText: string) => {
      for (let i = 0; i < merged.length; i++) {
        if (consumedIndices.has(i) || merged[i].speaker !== speaker) continue;
        const candidateNorm = normalizeTranscriptText(merged[i].text);
        if (!candidateNorm || !normText) continue;
        if (
          candidateNorm === normText ||
          (candidateNorm.length >= 6 && normText.includes(candidateNorm)) ||
          (normText.length >= 6 && candidateNorm.includes(normText))
        ) {
          consumedIndices.add(i);
          return true;
        }
      }
      return false;
    };

    const eventTranscripts = polledEvents.filter((ev) => ev.event_type === "transcript");
    const matchedLocalNorms: string[] = [];

    for (const ev of eventTranscripts) {
      const text = String(ev.payload?.text ?? "").trim();
      if (!text) continue;
      const speaker: "caller" | "agent" = ev.payload?.role === "assistant" ? "agent" : "caller";
      const normText = normalizeTranscriptText(text);

      if (speaker === "caller") {
        matchedLocalNorms.push(normText);
      }

      if (hasStreamMatch(speaker, normText)) {
        continue;
      }

      const ts = parseIsoMs(ev.ts_iso);
      merged.push({
        key: `ev-${ev.id}-${ev.turn_id}-${speaker}`,
        speaker,
        text,
        timestampMs: ts,
        timeLabel: ev.ts_iso?.slice(11, 19) || formatTimeLabel(ts),
        isFinal: true,
      });
    }

    const unusedLocalNorms = [...matchedLocalNorms];
    for (const typed of localTyped) {
      const normTyped = normalizeTranscriptText(typed.text);
      const matchIdx = unusedLocalNorms.indexOf(normTyped);
      if (matchIdx !== -1) {
        unusedLocalNorms.splice(matchIdx, 1);
        continue;
      }
      merged.push({
        key: typed.key,
        speaker: "caller",
        text: typed.text,
        timestampMs: typed.timestampMs,
        timeLabel: formatTimeLabel(typed.timestampMs),
        isFinal: true,
      });
    }

    return merged.sort((a, b) => a.timestampMs - b.timestampMs);
  }, [seedTranscripts, liveSegments, transcriptions, polledEvents, localTyped]);

  useEffect(() => {
    onSnapshotTranscripts(transcriptEntries);
  }, [transcriptEntries, onSnapshotTranscripts]);

  useEffect(() => {
    const box = transcriptBoxRef.current;
    if (!box) return;
    const last = transcriptEntries[transcriptEntries.length - 1];
    const sig = `${transcriptEntries.length}:${last?.key ?? ""}:${last?.text.length ?? 0}:${last?.isFinal ?? true}`;
    const changed = sig !== prevScrollSigRef.current;
    const addedNew = transcriptEntries.length > prevEntriesLenRef.current;
    const hasStreaming = Boolean(last && !last.isFinal);
    const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 180;
    const reduced = typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (changed && (addedNew || hasStreaming || nearBottom)) {
      if (transcriptEndRef.current) {
        transcriptEndRef.current.scrollIntoView({
          behavior: addedNew && !reduced ? "smooth" : "auto",
          block: "end",
        });
      } else {
        box.scrollTop = box.scrollHeight;
      }
    }
    prevScrollSigRef.current = sig;
    prevEntriesLenRef.current = transcriptEntries.length;
  }, [transcriptEntries]);

  const pillState = derivePillState(state, polledEvents, Boolean(audioTrack), isReconnecting);
  const micEnabled = micToggle.enabled;
  const remoteAgentStreamTrack = audioTrack?.publication?.track?.mediaStreamTrack ?? null;
  const telemetryPulseKey = `${polledEvents.length}:${state}`;
  const showAudioUnlockBanner =
    !canPlayAudio && (connectionState === ConnectionState.Connected || Boolean(audioTrack));

  return (
    <section
      className={cn("surface-module voice-module", mobileHidden && "mobile-hidden-pane")}
      aria-labelledby="caller-heading"
    >
      <div className="voice-head-band">
        <div className="voice-head-top">
          <div className="voice-clinic-block">
            <h2 id="caller-heading" className="voice-stage-title">
              Apex Care Clinic
            </h2>
            <div className="voice-stage-sub">
              {verifiedPatientId ? (
                <span className="verified-inline-tag">
                  <ShieldCheck size={13} aria-hidden="true" />
                  Verified: {verifiedPatientName ?? verifiedPatientId}
                </span>
              ) : (
                <span>{isReconnecting ? "Reconnecting voice link…" : "Live voice call active"}</span>
              )}
            </div>
          </div>

          <div className="voice-head-pill">
            <ThinkingPill
              width={isMobile ? 154 : 212}
              height={isMobile ? 34 : 38}
              label={pillState.label}
              colors={pillState.colors}
              speed={pillState.speed}
              active={pillState.active}
              dots={pillState.dots}
              shimmer={pillState.shimmer}
              energy={audioEnergy}
              aria-label={pillState.ariaLabel}
            />
          </div>
        </div>

        <LanguageMarqueeRow />
      </div>

      {!verifiedPatientId && (
        <div className="voice-new-patient-hint">
          New patient? Just share your phone number on the call to set your 4-digit PIN.
        </div>
      )}

      <MobileStatusStrip summary={mobileStatusSummary} onOpen={onOpenMobileProof} />

      {showAudioUnlockBanner && (
        <div className="audio-unlock-banner" role="alert">
          <div style={{ display: "flex", alignItems: "center", gap: 10, minWidth: 0, flex: "1 1 200px" }}>
            <Volume2 size={18} color="#2dd4bf" style={{ flexShrink: 0 }} aria-hidden="true" />
            <div style={{ minWidth: 0 }}>
              <div style={{ fontWeight: 700, fontSize: 13.5, color: "var(--ink-primary)" }}>
                Speaker audio paused by browser
              </div>
              <div style={{ fontSize: 12, color: "var(--ink-secondary)" }}>
                Tap below so you can hear VeriDesk respond.
              </div>
            </div>
          </div>
          <button
            type="button"
            className="btn primary"
            onClick={() => void handleUnlockAudio()}
            style={{ minHeight: 44, flexShrink: 0 }}
          >
            <Volume2 size={15} aria-hidden="true" /> Tap to Unmute Agent Audio
          </button>
        </div>
      )}

      {isReconnecting && (
        <div className="media-recovery-card amber" role="status" aria-live="polite">
          <div style={{ display: "flex", alignItems: "center", gap: 10, minWidth: 0 }}>
            <Wifi size={16} color="#fbbf24" style={{ flexShrink: 0 }} aria-hidden="true" />
            <div style={{ fontSize: 12.5, color: "#fde68a", lineHeight: 1.45 }}>
              <strong>Reconnecting…</strong> Your conversation transcript and appointments remain safely saved.
            </div>
          </div>
        </div>
      )}

      {mediaIssue && (
        <MediaIssueBanner
          issue={mediaIssue}
          onRetry={() => void handleInCallRetryMic()}
          retrying={retryingMic}
        />
      )}

      <TranscriptFeed
        entries={transcriptEntries}
        emptyTitle="Listening…"
        emptySubtitle="Say hello or ask to book, reschedule, cancel, or check clinic timings."
        boxRef={transcriptBoxRef}
        endRef={transcriptEndRef}
      />

      <form onSubmit={sendTextTurn} className="composer-bar">
        <input
          type="text"
          className="input"
          style={{ flex: 1, minWidth: 0 }}
          autoComplete="off"
          enterKeyHint="send"
          aria-label="Type a message instead of speaking"
          placeholder="Type a message instead…"
          value={textInput}
          onChange={(e) => setTextInput(e.target.value)}
        />
        <button
          className="btn primary"
          type="submit"
          disabled={!textInput.trim()}
          aria-label="Send message"
          style={{ minHeight: 42, flexShrink: 0 }}
        >
          <Send size={14} aria-hidden="true" /> Send
        </button>
      </form>

      <VoiceAurora
        active={connectionState === ConnectionState.Connected || Boolean(audioTrack) || polledEvents.length > 0}
        voiceState={isReconnecting ? "reconnecting" : state}
        telemetryPulseKey={telemetryPulseKey}
        localStreamTrack={localMicStreamTrack}
        remoteStreamTrack={remoteAgentStreamTrack}
        micMuted={!micEnabled}
        onEnergyChange={setAudioEnergy}
      />

      <div className="voice-bottom-dock" role="region" aria-label="Active call controls">
        <div className="voice-dock-wave desktop-only-control" aria-label="Voice wave display">
          {isReconnecting ? (
            <span style={{ color: "#fde68a", fontSize: 12.5 }}>Reconnecting…</span>
          ) : audioTrack ? (
            <BarVisualizer state={state} barCount={10} trackRef={audioTrack} style={{ height: 26, width: "100%" }} />
          ) : (
            <span style={{ color: "var(--ink-muted)", fontSize: 12.5 }}>Connecting…</span>
          )}
        </div>

        <button
          type="button"
          className="btn subtle"
          onClick={() => void handleMicButtonClick()}
          disabled={micToggle.pending}
          aria-pressed={!micEnabled}
          aria-label={micEnabled ? "Mute microphone" : "Unmute microphone"}
          style={{ minHeight: 48, minWidth: 104, padding: "0 16px", fontWeight: 600 }}
        >
          {micEnabled ? <Mic size={16} color="#2dd4bf" aria-hidden="true" /> : <MicOff size={16} color="#f87171" aria-hidden="true" />}
          {micEnabled ? "Mute" : "Muted"}
        </button>

        <button
          type="button"
          className="btn danger voice-primary-cta"
          onClick={onEndCall}
          aria-label="End Call"
          style={{ flex: 1, maxWidth: 280 }}
        >
          <PhoneOff size={18} aria-hidden="true" /> End Call
        </button>
      </div>
    </section>
  );
}
