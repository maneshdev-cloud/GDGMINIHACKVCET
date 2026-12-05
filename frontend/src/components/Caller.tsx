import { memo, useEffect, useMemo, useRef, useState } from "react";
import {
  useAudioPlayback,
  useConnectionState,
  useMaybeRoomContext,
  useTrackToggle,
  useTranscriptions,
  useVoiceAssistant,
} from "@livekit/components-react";
import { ConnectionState, Participant, RemoteAudioTrack, RoomEvent, Track, type TranscriptionSegment } from "livekit-client";
import {
  AlertTriangle,
  ArrowDown,
  CalendarCheck2,
  Check,
  ChevronRight,
  Globe,
  Mic,
  MicOff,
  Pause,
  Phone,
  PhoneOff,
  Play,
  RefreshCw,
  Send,
  ShieldCheck,
  Stethoscope,
  Volume2,
  Wifi,
  X,
} from "lucide-react";
import type { AppointmentItem, CallEventItem, DoctorProfileItem } from "../App.tsx";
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
  segmentId?: string;
  speaker: "caller" | "agent";
  text: string;
  timestampMs: number;
  timeLabel: string;
  isFinal: boolean;
  language?: string;
}

export interface CallEndedSummaryData {
  events: CallEventItem[];
  appointments: AppointmentItem[];
  patientName: string | null;
}

interface CallerProps {
  connected: boolean;
  roomPreconnected?: boolean;
  hasRoomContext?: boolean;
  livekitConfigured?: boolean;
  startingCall?: boolean;
  roomName: string | null;
  sessionToken?: string | null;
  callSecret?: string | null;
  doctors?: DoctorProfileItem[];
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

export type SupportedLangCode = "en" | "hi" | "mr" | "hinglish";

const LANGUAGE_DISPLAY: Record<SupportedLangCode, { label: string; shortLabel: string }> = {
  en: { label: "English", shortLabel: "EN" },
  hi: { label: "हिन्दी (Hindi)", shortLabel: "हिन्दी" },
  hinglish: { label: "Hinglish", shortLabel: "Hinglish" },
  mr: { label: "मराठी (Marathi)", shortLabel: "मराठी" },
};

function normalizeLangCode(raw: unknown): SupportedLangCode | null {
  const v = String(raw ?? "").trim().toLowerCase();
  if (!v) return null;
  if (v === "mr" || v === "mr-in" || v === "marathi") return "mr";
  if (v === "hi" || v === "hi-in" || v === "hindi") return "hi";
  if (v === "hinglish") return "hinglish";
  if (v === "en" || v === "en-in" || v === "en-us" || v === "english") return "en";
  return null;
}

const MR_DEVANAGARI_RE =
  /[\u0933\u0972]|(?:^|\s)(?:मला|माझं|माझ्या|माझा|माझी|तुम्ही|तुमचं|आहे|नाही|हवं|हवी|पाहिजे|भेटेल|उद्या|सकाळी|संध्याकाळी|बुक|रद्द|बदल|कृपया|कधी|डॉक्टर|अपॉइंटमेंट|नोंदवायची)(?=$|\s|[.,?!।])/u;
const MR_LATIN_RE =
  /\b(?:mala|mazha|maza|mazi|tumhi|aahe|ahe|nahi|hava|pahije|udya|sakali|sandhyakali|krupaya|kadhi|bhetel)\b/i;
const HINGLISH_LATIN_RE =
  /\b(?:mujhe|mera|meri|chahiye|baje|kal|aaj|subah|shaam|karni|karna|kara|dijiye|hai|hain|nahi|haan|namaste|kripya|doctor\s+se|appointment\s+chahiye)\b/i;

function detectDisplayLanguage(text: string, hint?: unknown): SupportedLangCode {
  const explicit = normalizeLangCode(hint);
  if (explicit) return explicit;
  if (/[\u0900-\u097F]/.test(text)) {
    return MR_DEVANAGARI_RE.test(text) ? "mr" : "hi";
  }
  if (MR_LATIN_RE.test(text)) return "mr";
  if (HINGLISH_LATIN_RE.test(text)) return "hinglish";
  return "en";
}

function deriveActiveLanguage(
  polledEvents: CallEventItem[],
  entries: TranscriptEntry[],
  isLiveContext: boolean,
): { code: SupportedLangCode; isDetected: boolean } {
  for (let i = polledEvents.length - 1; i >= 0; i--) {
    const ev = polledEvents[i];
    if (ev.event_type === "language_detected" || ev.event_type === "transcript") {
      const explicit = normalizeLangCode(ev.payload?.language);
      if (explicit) return { code: explicit, isDetected: true };
      const text = String(ev.payload?.text ?? "").trim();
      if (text) return { code: detectDisplayLanguage(text), isDetected: true };
    }
  }
  for (let i = entries.length - 1; i >= 0; i--) {
    const ent = entries[i];
    const explicit = normalizeLangCode(ent.language);
    if (explicit) return { code: explicit, isDetected: true };
    if (ent.text.trim()) return { code: detectDisplayLanguage(ent.text), isDetected: true };
  }
  return { code: "en", isDetected: isLiveContext };
}

function mergeTranscriptEntries({
  baseEntries,
  polledEvents,
  typedEntries,
  preferStreamDedup: _preferStreamDedup,
  ignorePolledAssistantTranscripts = false,
}: {
  baseEntries: TranscriptEntry[];
  polledEvents: CallEventItem[];
  typedEntries: Array<{ key: string; text: string; timestampMs: number }>;
  preferStreamDedup: boolean;
  ignorePolledAssistantTranscripts?: boolean;
}): TranscriptEntry[] {
  const merged: TranscriptEntry[] = [];
  const segIndexByKey = new Map<string, number>();

  const findDuplicateEntryIdx = (speaker: "caller" | "agent", normText: string, tsMs: number): number => {
    if (!normText) return -1;
    for (let i = 0; i < merged.length; i++) {
      const candidate = merged[i];
      if (candidate.speaker !== speaker) continue;
      const candidateNorm = normalizeTranscriptText(candidate.text);
      if (!candidateNorm) continue;
      const exactSame = candidateNorm === normText;
      const nearInTime = Math.abs(candidate.timestampMs - tsMs) <= 12000;
      const substringSameTurn =
        nearInTime &&
        ((candidateNorm.length >= 6 && normText.includes(candidateNorm)) ||
          (normText.length >= 6 && candidateNorm.includes(normText)));
      if ((exactSame && nearInTime) || substringSameTurn) {
        return i;
      }
    }
    return -1;
  };

  for (const entry of baseEntries) {
    const normText = normalizeTranscriptText(entry.text);
    const segMapKey = entry.segmentId ? `${entry.speaker}:${entry.segmentId}` : null;
    const existingById = segMapKey ? segIndexByKey.get(segMapKey) : undefined;
    const existingIdx =
      existingById !== undefined ? existingById : findDuplicateEntryIdx(entry.speaker, normText, entry.timestampMs);
    if (existingIdx !== undefined && existingIdx >= 0) {
      const prev = merged[existingIdx];
      merged[existingIdx] = {
        ...prev,
        text: entry.text.length >= prev.text.length || entry.isFinal ? entry.text : prev.text,
        isFinal: prev.isFinal || entry.isFinal,
      };
      if (segMapKey) segIndexByKey.set(segMapKey, existingIdx);
      continue;
    }
    merged.push(entry);
    if (segMapKey) {
      segIndexByKey.set(segMapKey, merged.length - 1);
    }
  }

  const matchedCallerNorms: string[] = [];

  for (const ev of polledEvents) {
    if (ev.event_type !== "transcript") continue;
    const text = String(ev.payload?.text ?? "").trim();
    if (!text) continue;

    const speaker: "caller" | "agent" = ev.payload?.role === "assistant" ? "agent" : "caller";
    if (ignorePolledAssistantTranscripts && speaker === "agent") {
      continue;
    }
    const normText = normalizeTranscriptText(text);
    const segRaw = ev.payload?.segment_id;
    const segId = typeof segRaw === "string" && segRaw.trim() ? segRaw.trim() : null;
    const isFinal = ev.payload?.final !== false;
    const language = detectDisplayLanguage(text, ev.payload?.language);
    const ts = parseIsoMs(ev.ts_iso);

    if (speaker === "caller") {
      matchedCallerNorms.push(normText);
    }

    const segMapKey = segId ? `${speaker}:${segId}` : null;
    const existingById = segMapKey ? segIndexByKey.get(segMapKey) : undefined;
    const existingIdx = existingById !== undefined ? existingById : findDuplicateEntryIdx(speaker, normText, ts);

    if (existingIdx !== undefined && existingIdx >= 0) {
      const prev = merged[existingIdx];
      if (prev.isFinal && !isFinal) {
        if (segMapKey) segIndexByKey.set(segMapKey, existingIdx);
        continue;
      }
      const nextText = !isFinal && prev.text.length > text.length ? prev.text : text.length >= prev.text.length || isFinal ? text : prev.text;
      merged[existingIdx] = {
        ...prev,
        text: nextText,
        isFinal: prev.isFinal || isFinal,
        language,
      };
      if (segMapKey) {
        segIndexByKey.set(segMapKey, existingIdx);
      }
      continue;
    }

    const entryKey = segId ? `seg-${speaker}-${segId}` : `ev-${ev.id}-${ev.turn_id}-${speaker}`;
    merged.push({
      key: entryKey,
      segmentId: segId ?? undefined,
      speaker,
      text,
      timestampMs: ts,
      timeLabel: ev.ts_iso?.slice(11, 19) || formatTimeLabel(ts),
      isFinal,
      language,
    });
    if (segMapKey) {
      segIndexByKey.set(segMapKey, merged.length - 1);
    }
  }

  const unusedCallerNorms = [...matchedCallerNorms];
  for (const typed of typedEntries) {
    const normTyped = normalizeTranscriptText(typed.text);
    const matchIdx = unusedCallerNorms.indexOf(normTyped);
    if (matchIdx !== -1) {
      unusedCallerNorms.splice(matchIdx, 1);
      continue;
    }
    if (findDuplicateEntryIdx("caller", normTyped, typed.timestampMs) !== -1) {
      continue;
    }
    merged.push({
      key: typed.key,
      speaker: "caller",
      text: typed.text,
      timestampMs: typed.timestampMs,
      timeLabel: formatTimeLabel(typed.timestampMs),
      isFinal: true,
      language: detectDisplayLanguage(typed.text),
    });
  }

  return merged.sort((a, b) => a.timestampMs - b.timestampMs);
}

function derivePillState(
  agentState: string,
  events: CallEventItem[],
  hasAudioTrack: boolean,
  isReconnecting = false,
  isOnHold = false,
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

  if (isOnHold) {
    return {
      label: "On Hold",
      colors: RECOVERY_GOLD_PALETTE,
      speed: 0.25,
      active: true,
      dots: false,
      shimmer: false,
      ariaLabel: "Voice call is on hold",
    };
  }

  const maxTurnId = events.reduce((max, ev) => (ev.turn_id > max ? ev.turn_id : max), -1);
  const turnEvents = maxTurnId >= 0 ? events.filter((ev) => ev.turn_id === maxTurnId) : [];

  // HARD RULE: Never show verified mutation outcomes unless current turn has a db_verified === true receipt.
  let verifiedReceiptEv: CallEventItem | null = null;
  for (let i = turnEvents.length - 1; i >= 0; i--) {
    const ev = turnEvents[i];
    if (ev.event_type === "tool_result") {
      const toolName = String(ev.payload?.tool ?? "");
      const out = (ev.payload?.output ?? {}) as Record<string, unknown>;
      if (
        out.db_verified === true &&
        (toolName === "book_appointment" ||
          toolName === "reschedule_appointment" ||
          toolName === "cancel_appointment" ||
          toolName === "get_operation_status" ||
          out.committed === true ||
          out.operation === "book" ||
          out.operation === "reschedule" ||
          out.operation === "cancel")
      ) {
        verifiedReceiptEv = ev;
        break;
      }
    } else if (
      (ev.event_type === "db_verified" || ev.event_type === "reconciled") &&
      ev.payload?.db_verified === true
    ) {
      verifiedReceiptEv = ev;
      break;
    }
  }
  const hasTurnDbReceipt = verifiedReceiptEv !== null;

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

  if (hasTurnDbReceipt && verifiedReceiptEv) {
    const recTool = String(verifiedReceiptEv.payload?.tool ?? "");
    const recOut = (
      verifiedReceiptEv.event_type === "tool_result" ? verifiedReceiptEv.payload?.output : verifiedReceiptEv.payload
    ) as Record<string, unknown>;
    const recOp = String(recOut?.operation ?? "");
    if (recOp === "cancel" || recTool === "cancel_appointment") {
      return {
        label: "Appointment cancelled",
        colors: RECOVERY_GOLD_PALETTE,
        speed: 0.4,
        active: true,
        dots: false,
        shimmer: true,
        ariaLabel: "Appointment cancelled in clinic records",
      };
    }
    if (recOp === "reschedule" || recTool === "reschedule_appointment") {
      return {
        label: "Appointment rescheduled",
        colors: EMERALD_PALETTE,
        speed: 0.45,
        active: true,
        dots: false,
        shimmer: true,
        ariaLabel: "Appointment rescheduled in clinic records",
      };
    }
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
    const toolName = String(latestStateChange?.payload?.tool ?? latestToolEv?.payload?.tool ?? "");
    if (toolName === "list_available_slots") {
      return {
        label: "Checking slots",
        colors: COOL_TEAL_INDIGO,
        speed: 1.6,
        active: true,
        dots: true,
        shimmer: true,
        ariaLabel: "Checking available slots",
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
        label: "Rescheduling",
        colors: WARM_PALETTE,
        speed: 1.3,
        active: true,
        dots: true,
        shimmer: true,
        ariaLabel: "Rescheduling appointment",
      };
    }
    if (toolName === "cancel_appointment") {
      return {
        label: "Cancelling appointment",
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

function LanguageStatusRow({
  polledEvents,
  entries,
  isLiveContext,
}: {
  polledEvents: CallEventItem[];
  entries: TranscriptEntry[];
  isLiveContext: boolean;
}) {
  const activeLang = deriveActiveLanguage(polledEvents, entries, isLiveContext);
  const langInfo = LANGUAGE_DISPLAY[activeLang.code];

  return (
    <div className="voice-language-row">
      <div
        className="active-lang-pill"
        data-lang={activeLang.code}
        data-testid="active-language-pill"
        role="status"
        aria-live="polite"
        aria-label={`Active conversation language: ${langInfo.label}`}
      >
        <span className="active-lang-dot" aria-hidden="true" />
        <Globe size={13} aria-hidden="true" />
        <span className="active-lang-text">
          {activeLang.isDetected ? langInfo.label : `Auto · ${langInfo.label}`}
        </span>
      </div>

      <div
        className="lang-marquee-chip desktop-only-control"
        aria-label="Supported languages: English, Hindi, Hinglish, Marathi"
      >
        <TextMarquee
          speed={1.4}
          itemHeight={32}
          height={32}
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
                lineHeight: 1.45,
              }}
            >
              {lang}
            </span>
          ))}
        </TextMarquee>
      </div>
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

const DOCTOR_SPEECH_TRIGGER_RE =
  /\b(?:which\s+doctor|prefer\s+dr|select\s+(?:a\s+)?doctor|tap\s+a\s+doctor|kaun\s*se?\s+doctor|kon\s*se?\s+doctor|kis\s+doctor)\b|(?:mehta.*sharma)|(?:general\s+physician.*specialist)/i;

function shouldEventShowDoctorCards(ev: CallEventItem): boolean {
  if (ev.event_type === "doctor_cards") return true;
  if (ev.event_type === "tool_result") {
    const tool = String(ev.payload?.tool ?? "");
    if (tool === "list_doctors") return true;
    if (tool === "list_available_slots") {
      const out = (ev.payload?.output ?? {}) as Record<string, unknown>;
      const slots = Array.isArray(out.slots) ? out.slots : [];
      const docIds = new Set(
        slots
          .map((s) => (s && typeof s === "object" ? String((s as Record<string, unknown>).doctor_id ?? "") : ""))
          .filter(Boolean),
      );
      if (docIds.size >= 2 || out.exact_match === false) return true;
    }
  }
  return false;
}

function DoctorSelectionCardsDeck({
  deckKey,
  doctors,
  selectedDoctorId,
  onSelect,
}: {
  deckKey: string;
  doctors: DoctorProfileItem[];
  selectedDoctorId?: string;
  onSelect: (doc: DoctorProfileItem, deckKey: string) => void;
}) {
  if (!doctors.length) return null;
  return (
    <div className="chat-doctor-deck" role="group" aria-label="Interactive clinic doctor options">
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, fontWeight: 650, color: "#5eead4" }}>
          <Stethoscope size={13} aria-hidden="true" />
          Choose your doctor — tap to select or speak naturally
        </span>
      </div>

      <div className="chat-doctor-grid">
        {doctors.slice(0, 3).map((doc) => {
          const isSpecialist =
            (doc.role_type || doc.specialty || "").toLowerCase().includes("specialist");
          const roleLabel = isSpecialist ? "Specialist" : "General Physician (MD)";
          const isSelected = selectedDoctorId === doc.id;
          return (
            <div key={`${deckKey}-${doc.id}`} className={`chat-doctor-card ${isSelected ? "selected" : ""}`}>
              <div style={{ display: "flex", flexDirection: "column", gap: 5 }}>
                <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 6 }}>
                  <strong style={{ fontSize: 13, color: "var(--ink-primary)", lineHeight: 1.3 }}>{doc.name}</strong>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                  <span className={`doc-role-badge ${isSpecialist ? "specialist" : ""}`}>{roleLabel}</span>
                  <span className="mono" style={{ fontSize: 11, color: "var(--ink-muted)" }}>
                    ₹{doc.fee_inr}
                  </span>
                </div>
                <div style={{ fontSize: 11.5, color: "var(--ink-secondary)", lineHeight: 1.4 }}>
                  {doc.bio_short || doc.default_service || doc.specialty}
                </div>
              </div>

              <button
                type="button"
                className={`chat-doctor-select-btn ${isSelected ? "selected" : ""}`}
                onClick={() => onSelect(doc, deckKey)}
                aria-pressed={isSelected}
                aria-label={`Select ${doc.name}`}
              >
                {isSelected && <Check size={13} aria-hidden="true" />}
                {isSelected ? "Selected" : "Select"}
              </button>
            </div>
          );
        })}
      </div>
    </div>
  );
}

const TranscriptFeed = memo(function TranscriptFeed({
  entries,
  emptyTitle,
  emptySubtitle,
  doctors = [],
  polledEvents = [],
  selectedDecks = {},
  onSelectDoctorCard,
}: {
  entries: TranscriptEntry[];
  emptyTitle: string;
  emptySubtitle: string;
  doctors?: DoctorProfileItem[];
  polledEvents?: CallEventItem[];
  selectedDecks?: Record<string, string>;
  onSelectDoctorCard?: (doc: DoctorProfileItem, deckKey: string) => void;
}) {
  const internalBoxRef = useRef<HTMLDivElement>(null);
  const innerListRef = useRef<HTMLDivElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const isUserNearBottomRef = useRef<boolean>(true);
  const metricsRef = useRef<{ top: number; height: number; client: number }>({ top: 0, height: 0, client: 0 });
  const [showJumpLatest, setShowJumpLatest] = useState(false);

  const pinToBottomSync = (box: HTMLDivElement) => {
    box.scrollTop = box.scrollHeight;
    isUserNearBottomRef.current = true;
    setShowJumpLatest(false);
    metricsRef.current = { top: box.scrollTop, height: box.scrollHeight, client: box.clientHeight };
  };

  const scrollToBottom = (behavior: ScrollBehavior = "auto") => {
    const box = internalBoxRef.current;
    if (!box || box.clientHeight === 0) return;
    isUserNearBottomRef.current = true;
    setShowJumpLatest(false);
    if (behavior === "smooth" && typeof box.scrollTo === "function") {
      box.scrollTo({ top: box.scrollHeight, behavior: "smooth" });
      metricsRef.current = { top: box.scrollHeight - box.clientHeight, height: box.scrollHeight, client: box.clientHeight };
    } else {
      pinToBottomSync(box);
    }
  };

  const handleScroll = () => {
    const box = internalBoxRef.current;
    if (!box || box.clientHeight === 0) return;
    const prev = metricsRef.current;
    const distanceFromBottom = box.scrollHeight - box.scrollTop - box.clientHeight;
    const layoutChanged = box.scrollHeight !== prev.height || box.clientHeight !== prev.client;
    const userScrolledUp = box.scrollTop < prev.top - 2;

    if (isUserNearBottomRef.current && layoutChanged && !userScrolledUp && distanceFromBottom > 80) {
      pinToBottomSync(box);
      return;
    }

    const near = distanceFromBottom <= 80;
    isUserNearBottomRef.current = near;
    setShowJumpLatest(!near && box.scrollHeight > box.clientHeight + 24);
    metricsRef.current = { top: box.scrollTop, height: box.scrollHeight, client: box.clientHeight };
  };

  useEffect(() => {
    const inner = innerListRef.current;
    const box = internalBoxRef.current;
    if (!box || typeof ResizeObserver === "undefined") return;
    const syncLayoutScroll = () => {
      if (box.clientHeight === 0) return;
      if (isUserNearBottomRef.current) {
        pinToBottomSync(box);
      } else {
        const distanceFromBottom = box.scrollHeight - box.scrollTop - box.clientHeight;
        setShowJumpLatest(distanceFromBottom > 80 && box.scrollHeight > box.clientHeight + 24);
        metricsRef.current = { top: box.scrollTop, height: box.scrollHeight, client: box.clientHeight };
      }
    };
    const observer = new ResizeObserver(syncLayoutScroll);
    if (inner) observer.observe(inner);
    observer.observe(box);
    window.addEventListener("resize", syncLayoutScroll);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", syncLayoutScroll);
    };
  }, []);

  const lastEntry = entries[entries.length - 1];
  const scrollTriggerSig = `${entries.length}:${lastEntry?.key ?? ""}:${lastEntry?.text.length ?? 0}:${lastEntry?.isFinal ?? true}:${polledEvents.length}`;
  useEffect(() => {
    if (isUserNearBottomRef.current) {
      scrollToBottom("auto");
    }
  }, [scrollTriggerSig]);

  const triggerEvents = polledEvents.filter(shouldEventShowDoctorCards);
  const triggerEventMs = triggerEvents.map((e) => parseIsoMs(e.ts_iso));
  const usedEventIndices = new Set<number>();

  const renderedNodes: React.ReactNode[] = [];
  for (let idx = 0; idx < entries.length; idx++) {
    const entry = entries[idx];
    const langCode = detectDisplayLanguage(entry.text, entry.language);
    const langShort = LANGUAGE_DISPLAY[langCode].shortLabel;

    let attachedDeckKey: string | null = null;
    if (entry.speaker === "agent" && DOCTOR_SPEECH_TRIGGER_RE.test(entry.text)) {
      attachedDeckKey = `speech-${entry.key}`;
    }
    if (entry.speaker === "agent") {
      for (let ei = 0; ei < triggerEventMs.length; ei++) {
        if (usedEventIndices.has(ei)) continue;
        const evMs = triggerEventMs[ei];
        const belongsToThisTurn =
          evMs >= entry.timestampMs - 15000 &&
          (evMs <= entry.timestampMs + 2500 || idx === entries.length - 1);
        if (belongsToThisTurn) {
          usedEventIndices.add(ei);
          if (!attachedDeckKey) {
            attachedDeckKey = `ev-${triggerEvents[ei].id}`;
          }
        }
      }
    }

    renderedNodes.push(
      <div
        key={entry.key}
        data-segment-id={entry.segmentId ?? entry.key}
        data-speaker={entry.speaker}
        data-final={entry.isFinal ? "true" : "false"}
        data-lang={langCode}
        className={`msg-row ${entry.speaker === "caller" ? "caller" : "agent"}${entry.isFinal ? "" : " streaming"}`}
      >
        <div className="msg-meta">
          {!entry.isFinal && <span className="vd-live-dot" aria-hidden="true" />}
          <span className={`msg-author ${entry.speaker === "agent" ? "agent" : "caller"}`}>
            {entry.speaker === "agent" ? "VeriDesk" : "You"}
          </span>
          <span className="msg-lang-tag">{langShort}</span>
          <span className="msg-time">
            {!entry.isFinal ? "Live… · " : ""}
            {entry.timeLabel}
          </span>
        </div>
        <div className="msg-body">
          {entry.text}
          {!entry.isFinal && <span className="vd-stream-cursor" aria-hidden="true" />}
        </div>
      </div>,
    );

    if (attachedDeckKey && doctors.length > 0 && onSelectDoctorCard) {
      renderedNodes.push(
        <DoctorSelectionCardsDeck
          key={`deck-${attachedDeckKey}`}
          deckKey={attachedDeckKey}
          doctors={doctors}
          selectedDoctorId={selectedDecks[attachedDeckKey]}
          onSelect={onSelectDoctorCard}
        />,
      );
    }
  }

  // If a doctor_cards or multi-doctor tool event occurred without any trailing assistant message yet, show deck cleanly at bottom.
  const unmatchedEvents = triggerEvents.filter((_, i) => !usedEventIndices.has(i));
  if (unmatchedEvents.length > 0 && doctors.length > 0 && onSelectDoctorCard) {
    const tailEv = unmatchedEvents[unmatchedEvents.length - 1];
    const tailKey = `tail-${tailEv.id}-${tailEv.turn_id}`;
    renderedNodes.push(
      <DoctorSelectionCardsDeck
        key={`deck-${tailKey}`}
        deckKey={tailKey}
        doctors={doctors}
        selectedDoctorId={selectedDecks[tailKey]}
        onSelect={onSelectDoctorCard}
      />,
    );
  }

  return (
    <div className="transcript-stage-wrap">
      <div
        ref={internalBoxRef}
        className="transcript-stream"
        role="log"
        aria-live="polite"
        aria-label="Live conversation transcript"
        onScroll={handleScroll}
      >
        <div ref={innerListRef} className="transcript-inner-list">
          {renderedNodes.length === 0 ? (
            <div className="transcript-empty-stage">
              <AcousticStageIllustration />
              <div style={{ fontWeight: 650, fontSize: 14.5, color: "var(--ink-primary)" }}>{emptyTitle}</div>
              <div style={{ fontSize: 13, color: "var(--ink-muted)", lineHeight: 1.5 }}>{emptySubtitle}</div>
            </div>
          ) : (
            renderedNodes
          )}
          <div ref={endRef} aria-hidden="true" style={{ height: 1, flexShrink: 0 }} />
        </div>
      </div>

      {showJumpLatest && (
        <button
          type="button"
          className="jump-latest-pill"
          data-testid="jump-latest-pill"
          onClick={() => {
            const reduced =
              typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
            scrollToBottom(reduced ? "auto" : "smooth");
          }}
          aria-label="Jump to latest transcript message"
        >
          <ArrowDown size={13} aria-hidden="true" />
          Jump to latest
        </button>
      )}
    </div>
  );
});

export function Caller(props: CallerProps) {
  const [isMobile, setIsMobile] = useState(() => (typeof window !== "undefined" ? window.innerWidth < 768 : false));
  const [simTyped, setSimTyped] = useState<Array<{ key: string; text: string; timestampMs: number }>>([]);
  const [simSelectedDecks, setSimSelectedDecks] = useState<Record<string, string>>({});
  const isWarmConnected = Boolean(props.roomPreconnected);
  const voiceUnavailable = props.livekitConfigured === false;

  useEffect(() => {
    if (props.polledEvents.length === 0 && props.preservedTranscripts.length === 0) {
      setSimTyped([]);
      setSimSelectedDecks({});
    }
  }, [props.polledEvents.length, props.preservedTranscripts.length]);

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

  const simTranscripts = useMemo<TranscriptEntry[]>(
    () =>
      mergeTranscriptEntries({
        baseEntries: props.preservedTranscripts,
        polledEvents: props.polledEvents,
        typedEntries: simTyped,
        preferStreamDedup: false,
      }),
    [props.polledEvents, props.preservedTranscripts, simTyped],
  );

  const handleSimDoctorCardSelect = async (doc: DoctorProfileItem, deckKey: string) => {
    const isSpec = (doc.role_type || doc.specialty || "").toLowerCase().includes("specialist");
    const selectionText = `I'd like to select ${doc.name} (${isSpec ? "Specialist" : "General Physician MD"}).`;
    const now = Date.now();
    const selId = `${deckKey}-${doc.id}`;
    setSimSelectedDecks((prev) => ({ ...prev, [deckKey]: doc.id }));
    setSimTyped((prev) => [...prev, { key: `sim-doc-${now}`, text: selectionText, timestampMs: now }]);
    if (props.sessionToken && props.callSecret) {
      try {
        await fetch(`/api/session/${props.sessionToken}/input`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            text: selectionText,
            doctor_id: doc.id,
            doctor_name: doc.name,
            call_secret: props.callSecret,
            selection_id: selId,
          }),
        });
      } catch {
        // Non-blocking in offline simulation preview
      }
    }
  };

  if (!props.connected || !props.hasRoomContext) {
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
            label: voiceUnavailable ? "Offline" : "Ready",
            colors: IDLE_OBSIDIAN_TEAL,
            speed: 0.35,
            active: true,
            dots: false,
            shimmer: false,
            ariaLabel: voiceUnavailable ? "Voice server offline fallback mode" : "VeriDesk ready",
          };

    const startBlockedByInsecure = props.mediaIssue?.kind === "insecure";
    const startButtonLabel = props.startingCall
      ? "Connecting…"
      : voiceUnavailable
        ? "Retry Voice Connection"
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
                  <span>
                    {hasEvents
                      ? "Zero-token sync active"
                      : voiceUnavailable
                        ? "Offline fallback · Voice server not configured"
                        : isWarmConnected
                          ? "Voice link ready · Instant start"
                          : "Voice Reception · Vasai West"}
                  </span>
                )}
              </div>
            </div>

            <div className="voice-head-pill">
              <ThinkingPill
                width={isMobile ? 168 : 224}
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

          <LanguageStatusRow
            polledEvents={props.polledEvents}
            entries={simTranscripts}
            isLiveContext={hasEvents}
          />
        </div>

        {!props.verifiedPatientId && (
          <div className="voice-new-patient-slot">
            <div className="voice-new-patient-hint">
              New patient? Just share your phone number on the call to set your 4-digit PIN.
            </div>
          </div>
        )}

        <MobileStatusStrip summary={props.mobileStatusSummary} onOpen={props.onOpenMobileProof} />

        {voiceUnavailable && (
          <div
            className="media-recovery-card amber"
            role="status"
            aria-live="polite"
            data-testid="livekit-fallback-banner"
          >
            <div style={{ display: "flex", alignItems: "flex-start", gap: 10, minWidth: 0 }}>
              <Wifi size={16} color="#fbbf24" style={{ flexShrink: 0, marginTop: 2 }} aria-hidden="true" />
              <div style={{ fontSize: 12.5, color: "#fde68a", lineHeight: 1.45 }}>
                <strong>Offline Fallback Mode:</strong> LiveKit WebRTC is not configured on this server (add{" "}
                <code>LIVEKIT_URL</code>, <code>LIVEKIT_API_KEY</code>, and <code>LIVEKIT_API_SECRET</code> in{" "}
                <code>.env</code>). Clinic lookups and zero-token simulation remain available.
              </div>
            </div>
          </div>
        )}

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
          emptyTitle={voiceUnavailable ? "Offline fallback mode active" : "Ready for your voice call"}
          emptySubtitle={
            voiceUnavailable
              ? "LiveKit WebRTC credentials are not configured in .env. Add credentials to enable live audio, or run a zero-token simulation session against this desk."
              : "Tap Start Voice Call below to speak in English, Hindi, Hinglish, or Marathi. Verified booking details appear live alongside your conversation."
          }
          doctors={props.doctors ?? []}
          polledEvents={props.polledEvents}
          selectedDecks={simSelectedDecks}
          onSelectDoctorCard={(doc, key) => void handleSimDoctorCardSelect(doc, key)}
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
  sessionToken,
  callSecret,
  doctors = [],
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
  const [isMuted, setIsMuted] = useState(false);
  const [isOnHold, setIsOnHold] = useState(false);
  const [micBusy, setMicBusy] = useState(false);
  const [holdBusy, setHoldBusy] = useState(false);
  const wasMutedBeforeHoldRef = useRef(false);

  const micToggle = useTrackToggle({
    source: Track.Source.Microphone,
    captureOptions: VOICE_AUDIO_CAPTURE_OPTIONS,
    onDeviceError: (err) => {
      onMediaIssue(classifyMediaError(err));
    },
  });
  const [textInput, setTextInput] = useState("");
  const [localTyped, setLocalTyped] = useState<Array<{ key: string; text: string; timestampMs: number }>>([]);
  const [selectedDoctorDecks, setSelectedDoctorDecks] = useState<Record<string, string>>({});
  const [liveSegments, setLiveSegments] = useState<
    Record<
      string,
      { id: string; speaker: "caller" | "agent"; text: string; isFinal: boolean; timestampMs: number; language?: string }
    >
  >({});
  const [localMicStreamTrack, setLocalMicStreamTrack] = useState<MediaStreamTrack | null>(null);
  const [seedTranscripts] = useState<TranscriptEntry[]>(() => preservedTranscripts);

  const segTimestampsRef = useRef<Map<string, number>>(new Map());
  const prevStateRef = useRef<string>(state);
  const turnEndAtRef = useRef<number | null>(null);
  const activatedSignalRoomRef = useRef<string | null>(null);
  const micEnsureInFlightRef = useRef<Promise<void> | null>(null);

  const applyRemoteAudioHold = (held: boolean) => {
    const targetVolume = held ? 0 : 1;
    if (room) {
      for (const participant of room.remoteParticipants.values()) {
        for (const pub of participant.audioTrackPublications.values()) {
          const track = pub.track;
          if (track instanceof RemoteAudioTrack || (track && typeof (track as RemoteAudioTrack).setVolume === "function")) {
            (track as RemoteAudioTrack).setVolume(targetVolume);
          }
        }
      }
    }
    const vaTrack = audioTrack?.publication?.track;
    if (vaTrack && typeof (vaTrack as RemoteAudioTrack).setVolume === "function") {
      (vaTrack as RemoteAudioTrack).setVolume(targetVolume);
    }
  };

  useEffect(() => {
    applyRemoteAudioHold(isOnHold);
    if (!room) return;
    const onTrackSub = () => applyRemoteAudioHold(isOnHold);
    room.on(RoomEvent.TrackSubscribed, onTrackSub);
    return () => {
      room.off(RoomEvent.TrackSubscribed, onTrackSub);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [room, isOnHold, audioTrack]);

  useEffect(() => {
    if (connectionState === ConnectionState.Disconnected) {
      setIsMuted(false);
      setIsOnHold(false);
      wasMutedBeforeHoldRef.current = false;
    }
  }, [connectionState]);

  useEffect(() => {
    return () => {
      setIsMuted(false);
      setIsOnHold(false);
      wasMutedBeforeHoldRef.current = false;
    };
  }, []);

  const isReconnecting =
    connectionState === ConnectionState.Reconnecting ||
    connectionState === ConnectionState.SignalReconnecting;

  const readLiveMicStreamTrack = (): MediaStreamTrack | null => {
    if (!room) return null;
    const pub = room.localParticipant.getTrackPublication(Track.Source.Microphone);
    const mediaTrack = pub?.track?.mediaStreamTrack ?? null;
    return mediaTrack && mediaTrack.readyState === "live" && !pub?.isMuted ? mediaTrack : null;
  };

  useEffect(() => {
    if (!room || connectionState !== ConnectionState.Connected) return;
    void room.startAudio().catch(() => {
      // Autoplay blocked -> !canPlayAudio renders the 1-tap unmute banner
    });
    const roomKey = room.name || "active";
    if (activatedSignalRoomRef.current !== roomKey) {
      activatedSignalRoomRef.current = roomKey;
      try {
        const packet = new TextEncoder().encode(JSON.stringify({ type: "call_activate" }));
        void room.localParticipant.publishData(packet, { topic: "veridesk.control", reliable: true }).catch(() => {});
      } catch {
        // Non-blocking fallback handled cleanly by track publication
      }
    }

    const onRemoteJoin = () => {
      try {
        const packet = new TextEncoder().encode(JSON.stringify({ type: "call_activate" }));
        void room.localParticipant.publishData(packet, { topic: "veridesk.control", reliable: true }).catch(() => {});
      } catch {
        // Ignore if disconnecting
      }
    };
    room.on(RoomEvent.ParticipantConnected, onRemoteJoin);
    return () => {
      room.off(RoomEvent.ParticipantConnected, onRemoteJoin);
    };
  }, [room, connectionState]);

  useEffect(() => {
    if (!room || connectionState !== ConnectionState.Connected || isOnHold || isMuted) return;
    let disposed = false;

    const ensureMicPublished = async () => {
      if (disposed || isOnHold || isMuted) return;
      const existingLive = readLiveMicStreamTrack();
      if (existingLive) {
        setLocalMicStreamTrack(existingLive);
        return;
      }
      if (!micEnsureInFlightRef.current) {
        let run: Promise<void> | null = null;
        run = (async () => {
          try {
            await room.localParticipant.setMicrophoneEnabled(true, VOICE_AUDIO_CAPTURE_OPTIONS);
            if (!disposed) {
              setLocalMicStreamTrack(readLiveMicStreamTrack());
              onMediaIssue(null);
            }
          } catch (err) {
            if (!disposed) {
              onMediaIssue(classifyMediaError(err));
            }
          } finally {
            if (run && micEnsureInFlightRef.current === run) {
              micEnsureInFlightRef.current = null;
            }
          }
        })();
        micEnsureInFlightRef.current = run;
      }
      await micEnsureInFlightRef.current;
    };

    void ensureMicPublished();
    const retryA = window.setTimeout(() => {
      if (!disposed && !readLiveMicStreamTrack()) void ensureMicPublished();
    }, 450);
    const retryB = window.setTimeout(() => {
      if (!disposed && !readLiveMicStreamTrack()) void ensureMicPublished();
    }, 1500);

    return () => {
      disposed = true;
      window.clearTimeout(retryA);
      window.clearTimeout(retryB);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [room, connectionState, isOnHold, isMuted]);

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
          const segLanguage = (seg as TranscriptionSegment & { language?: string }).language;
          const nextLanguage = detectDisplayLanguage(text, segLanguage);
          if (!existing || existing.text !== text || existing.isFinal !== isFinal || existing.language !== nextLanguage) {
            next[seg.id] = {
              id: seg.id,
              speaker,
              text,
              isFinal,
              timestampMs: ts,
              language: nextLanguage,
            };
            changed = true;
          }
        }
        return changed ? next : prev;
      });
    };
    const syncLocalMicTrack = () => {
      setLocalMicStreamTrack(readLiveMicStreamTrack());
    };

    syncLocalMicTrack();
    room.on(RoomEvent.DataReceived, onData);
    room.on(RoomEvent.MediaDevicesError, onDevicesErr);
    room.on(RoomEvent.TranscriptionReceived, onTranscription);
    room.on(RoomEvent.LocalTrackPublished, syncLocalMicTrack);
    room.on(RoomEvent.LocalTrackUnpublished, syncLocalMicTrack);
    room.on(RoomEvent.TrackMuted, syncLocalMicTrack);
    room.on(RoomEvent.TrackUnmuted, syncLocalMicTrack);
    room.on(RoomEvent.ConnectionStateChanged, syncLocalMicTrack);
    return () => {
      room.off(RoomEvent.DataReceived, onData);
      room.off(RoomEvent.MediaDevicesError, onDevicesErr);
      room.off(RoomEvent.TranscriptionReceived, onTranscription);
      room.off(RoomEvent.LocalTrackPublished, syncLocalMicTrack);
      room.off(RoomEvent.LocalTrackUnpublished, syncLocalMicTrack);
      room.off(RoomEvent.TrackMuted, syncLocalMicTrack);
      room.off(RoomEvent.TrackUnmuted, syncLocalMicTrack);
      room.off(RoomEvent.ConnectionStateChanged, syncLocalMicTrack);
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
    } else if (state === "listening" || state === "idle") {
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

  const setLocalMicEnabled = async (enabled: boolean) => {
    if (room?.localParticipant) {
      await room.localParticipant.setMicrophoneEnabled(enabled, VOICE_AUDIO_CAPTURE_OPTIONS);
    } else {
      await micToggle.toggle(enabled, VOICE_AUDIO_CAPTURE_OPTIONS);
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
      if (!isOnHold && !isMuted) {
        await setLocalMicEnabled(true);
      }
      onMediaIssue(null);
    } catch (err) {
      onMediaIssue(classifyMediaError(err));
    } finally {
      setRetryingMic(false);
    }
  };

  const handleMicButtonClick = async () => {
    if (micBusy || micToggle.pending) return;
    unlockWebAudio();
    const nextMuted = !isMuted;
    setMicBusy(true);
    setIsMuted(nextMuted);
    wasMutedBeforeHoldRef.current = nextMuted;
    try {
      if (!isOnHold) {
        await setLocalMicEnabled(!nextMuted);
        if (!nextMuted) {
          onMediaIssue(null);
        }
      }
    } catch (err) {
      setIsMuted(!nextMuted);
      wasMutedBeforeHoldRef.current = !nextMuted;
      onMediaIssue(classifyMediaError(err));
    } finally {
      setMicBusy(false);
    }
  };

  const publishCallHoldState = async (held: boolean) => {
    if (!room) return;
    try {
      const packet = new TextEncoder().encode(JSON.stringify({ type: "call_hold", on_hold: held }));
      await room.localParticipant.publishData(packet, { topic: "veridesk.user_input", reliable: true });
    } catch {
      // Non-blocking if room is disconnecting
    }
  };

  const handleHoldButtonClick = async () => {
    if (holdBusy) return;
    unlockWebAudio();
    const nextHold = !isOnHold;
    setHoldBusy(true);
    try {
      if (nextHold) {
        wasMutedBeforeHoldRef.current = isMuted;
        setIsOnHold(true);
        applyRemoteAudioHold(true);
        await setLocalMicEnabled(false).catch(() => {});
        await publishCallHoldState(true);
      } else {
        const shouldRestoreMic = !wasMutedBeforeHoldRef.current;
        setIsOnHold(false);
        setIsMuted(wasMutedBeforeHoldRef.current);
        applyRemoteAudioHold(false);
        if (shouldRestoreMic) {
          await setLocalMicEnabled(true)
            .then(() => onMediaIssue(null))
            .catch((err) => onMediaIssue(classifyMediaError(err)));
        }
        await publishCallHoldState(false);
      }
    } finally {
      setHoldBusy(false);
    }
  };

  const handleEndCallClick = () => {
    setIsMuted(false);
    setIsOnHold(false);
    wasMutedBeforeHoldRef.current = false;
    applyRemoteAudioHold(false);
    onEndCall();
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

  const handleDoctorCardSelect = async (doc: DoctorProfileItem, deckKey: string) => {
    unlockWebAudio();
    const isSpec = (doc.role_type || doc.specialty || "").toLowerCase().includes("specialist");
    const selectionText = `I'd like to select ${doc.name} (${isSpec ? "Specialist" : "General Physician MD"}).`;
    const now = Date.now();
    const selId = `${deckKey}-${doc.id}`;
    setSelectedDoctorDecks((prev) => ({ ...prev, [deckKey]: doc.id }));
    setLocalTyped((prev) => [...prev, { key: `doc-sel-${now}`, text: selectionText, timestampMs: now }]);
    turnEndAtRef.current = performance.now();

    if (room) {
      let sentViaData = false;
      try {
        const packet = new TextEncoder().encode(
          JSON.stringify({
            type: "doctor_selected",
            doctor_id: doc.id,
            doctor_name: doc.name,
            text: selectionText,
            selection_id: selId,
          }),
        );
        await room.localParticipant.publishData(packet, { topic: "veridesk.user_input", reliable: true });
        sentViaData = true;
      } catch {
        // Fall through to lk.chat text channel below
      }
      if (!sentViaData) {
        try {
          await room.localParticipant.sendText(selectionText, { topic: "lk.chat" });
        } catch {
          // Ignore send failures while disconnecting
        }
      }
    }

    if (sessionToken && callSecret) {
      try {
        await fetch(`/api/session/${sessionToken}/input`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            text: selectionText,
            doctor_id: doc.id,
            doctor_name: doc.name,
            call_secret: callSecret,
            selection_id: selId,
          }),
        });
      } catch {
        // Non-blocking audit log
      }
    }
  };

  const rawTranscriptEntries = useMemo<TranscriptEntry[]>(() => {
    const streamMap = new Map<string, TranscriptEntry>();

    for (const seg of Object.values(liveSegments)) {
      const trimmed = seg.text.trim();
      if (!trimmed) continue;
      streamMap.set(seg.id, {
        key: `stream-${seg.id}`,
        segmentId: seg.id,
        speaker: seg.speaker,
        text: trimmed,
        timestampMs: seg.timestampMs,
        timeLabel: formatTimeLabel(seg.timestampMs),
        isFinal: seg.isFinal,
        language: detectDisplayLanguage(trimmed, seg.language),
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

      const nextText = existing && !isFinal && existing.text.length > text.length ? existing.text : text;
      streamMap.set(segKey, {
        key: `stream-${segKey}`,
        segmentId: segKey,
        speaker,
        text: nextText,
        timestampMs: ts,
        timeLabel: formatTimeLabel(ts),
        isFinal: Boolean(isFinal || existing?.isFinal),
        language: detectDisplayLanguage(nextText, attrs["lk.language"]),
      });
    }

    return mergeTranscriptEntries({
      baseEntries: [...seedTranscripts, ...Array.from(streamMap.values())],
      polledEvents,
      typedEntries: localTyped,
      preferStreamDedup: true,
      ignorePolledAssistantTranscripts: true,
    });
  }, [seedTranscripts, liveSegments, transcriptions, polledEvents, localTyped]);

  // LiveKit TranscriptSynchronizer (sync_transcription=True) already gates & paces word-by-word text with audio playback.
  const transcriptEntries = rawTranscriptEntries;

  useEffect(() => {
    onSnapshotTranscripts(transcriptEntries);
  }, [transcriptEntries, onSnapshotTranscripts]);

  const pillState = derivePillState(state, polledEvents, Boolean(audioTrack), isReconnecting, isOnHold);
  const micMutedForWave = isMuted || isOnHold || (!localMicStreamTrack && !micToggle.enabled);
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
                <span>
                  {isReconnecting
                    ? "Reconnecting voice link…"
                    : isOnHold
                      ? "Call on hold"
                      : "Live voice call active"}
                </span>
              )}
              {isOnHold && (
                <span
                  data-testid="call-hold-indicator"
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 4,
                    fontSize: 11,
                    fontWeight: 600,
                    padding: "2px 8px",
                    borderRadius: 999,
                    background: "rgba(245, 158, 11, 0.16)",
                    border: "1px solid rgba(251, 191, 36, 0.4)",
                    color: "#fde68a",
                  }}
                >
                  On Hold
                </span>
              )}
              {isMuted && !isOnHold && (
                <span
                  data-testid="mic-muted-indicator"
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 4,
                    fontSize: 11,
                    fontWeight: 600,
                    padding: "2px 8px",
                    borderRadius: 999,
                    background: "rgba(239, 68, 68, 0.14)",
                    border: "1px solid rgba(248, 113, 113, 0.4)",
                    color: "#fecaca",
                  }}
                >
                  <MicOff size={11} aria-hidden="true" />
                  Mic muted
                </span>
              )}
            </div>
          </div>

          <div className="voice-head-pill">
            <ThinkingPill
              width={isMobile ? 168 : 224}
              height={isMobile ? 34 : 38}
              label={pillState.label}
              colors={pillState.colors}
              speed={pillState.speed}
              active={pillState.active}
              dots={pillState.dots}
              shimmer={pillState.shimmer}
              energy={isOnHold ? 0 : state === "speaking" ? 0.56 : state === "thinking" ? 0.36 : 0.08}
              aria-label={pillState.ariaLabel}
            />
          </div>
        </div>

        <LanguageStatusRow
          polledEvents={polledEvents}
          entries={transcriptEntries}
          isLiveContext={true}
        />
      </div>

      {!verifiedPatientId && (
        <div className="voice-new-patient-slot">
          <div className="voice-new-patient-hint">
            New patient? Just share your phone number on the call to set your 4-digit PIN.
          </div>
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
        doctors={doctors}
        polledEvents={polledEvents}
        selectedDecks={selectedDoctorDecks}
        onSelectDoctorCard={(doc, key) => void handleDoctorCardSelect(doc, key)}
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

      <div style={{ opacity: isOnHold ? 0.35 : 1, transition: "opacity 220ms ease" }}>
        <VoiceAurora
          active={!isOnHold && (connectionState === ConnectionState.Connected || Boolean(audioTrack) || polledEvents.length > 0)}
          voiceState={isOnHold ? "idle" : isReconnecting ? "reconnecting" : state}
          telemetryPulseKey={telemetryPulseKey}
          localStreamTrack={localMicStreamTrack}
          remoteStreamTrack={remoteAgentStreamTrack}
          micMuted={micMutedForWave}
        />
      </div>

      <div className="voice-bottom-dock" role="region" aria-label="Active call controls">
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            gap: isMobile ? 8 : 10,
            width: "100%",
            minWidth: 0,
          }}
        >
          <div className="voice-dock-wave desktop-only-control" aria-label="Voice wave display">
            {isReconnecting ? (
              <span style={{ color: "#fde68a", fontSize: 12.5 }}>Reconnecting…</span>
            ) : isOnHold ? (
              <span style={{ color: "#fde68a", fontSize: 12.5 }}>Paused · Call on hold</span>
            ) : isMuted ? (
              <span style={{ color: "#fecaca", fontSize: 12.5 }}>Mic muted · Agent audio live</span>
            ) : !localMicStreamTrack ? (
              <span style={{ color: "#fde68a", fontSize: 12.5, fontWeight: 550 }}>
                {connectionState === ConnectionState.Connected ? "Activating mic…" : "Connecting…"}
              </span>
            ) : audioTrack ? (
              <span style={{ color: "var(--verdigris-400)", fontSize: 12.5, fontWeight: 550 }}>
                {state === "speaking" ? "VeriDesk speaking…" : state === "thinking" ? "Checking records…" : "Listening live"}
              </span>
            ) : (
              <span style={{ color: "var(--ink-muted)", fontSize: 12.5 }}>Connecting…</span>
            )}
          </div>

          <button
            type="button"
            className="btn subtle"
            onClick={() => void handleMicButtonClick()}
            disabled={micBusy || micToggle.pending}
            aria-pressed={isMuted}
            aria-label={isMuted ? "Unmute microphone" : "Mute microphone"}
            data-testid="call-mute-btn"
            style={{
              minHeight: 46,
              minWidth: isMobile ? 0 : 106,
              flex: isMobile ? "1 1 0" : "0 0 auto",
              padding: isMobile ? "0 10px" : "0 16px",
              fontWeight: 600,
              whiteSpace: "nowrap",
              touchAction: "manipulation",
              ...(isMuted
                ? {
                    background: "rgba(239, 68, 68, 0.16)",
                    borderColor: "rgba(248, 113, 113, 0.45)",
                    color: "#fecaca",
                  }
                : {}),
            }}
          >
            {isMuted ? <MicOff size={16} color="#f87171" aria-hidden="true" /> : <Mic size={16} color="#2dd4bf" aria-hidden="true" />}
            {isMuted ? "Muted" : "Mute"}
          </button>

          <button
            type="button"
            className="btn subtle"
            onClick={() => void handleHoldButtonClick()}
            disabled={holdBusy}
            aria-pressed={isOnHold}
            aria-label={isOnHold ? "Resume call" : "Place call on hold"}
            data-testid="call-hold-btn"
            style={{
              minHeight: 46,
              minWidth: isMobile ? 0 : 106,
              flex: isMobile ? "1 1 0" : "0 0 auto",
              padding: isMobile ? "0 10px" : "0 16px",
              fontWeight: 600,
              whiteSpace: "nowrap",
              touchAction: "manipulation",
              ...(isOnHold
                ? {
                    background: "rgba(245, 158, 11, 0.18)",
                    borderColor: "rgba(251, 191, 36, 0.5)",
                    color: "#fde68a",
                  }
                : {}),
            }}
          >
            {isOnHold ? <Play size={16} color="#fbbf24" aria-hidden="true" /> : <Pause size={16} color="#fbbf24" aria-hidden="true" />}
            {isOnHold ? "Resume" : "Hold"}
          </button>

          <button
            type="button"
            className="btn danger voice-primary-cta"
            onClick={handleEndCallClick}
            aria-label="End Call"
            data-testid="call-end-btn"
            style={{
              flex: isMobile ? "1.15 1 0" : "1 1 0",
              minHeight: 46,
              height: 46,
              minWidth: isMobile ? 0 : 132,
              maxWidth: isMobile ? undefined : 220,
              whiteSpace: "nowrap",
              touchAction: "manipulation",
            }}
          >
            <PhoneOff size={17} aria-hidden="true" /> End Call
          </button>
        </div>
      </div>
    </section>
  );
}
