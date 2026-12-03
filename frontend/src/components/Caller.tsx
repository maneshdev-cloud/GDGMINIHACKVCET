import { useEffect, useMemo, useRef, useState } from "react";
import {
  BarVisualizer,
  useMaybeRoomContext,
  useTrackToggle,
  useTranscriptions,
  useVoiceAssistant,
} from "@livekit/components-react";
import { RoomEvent, Track } from "livekit-client";
import { Globe, Mic, MicOff, Phone, PhoneOff, Send, ShieldCheck } from "lucide-react";
import type { CallEventItem } from "../App.tsx";
import { TextMarquee } from "./ui/text-marquee.tsx";
import { ThinkingPill } from "./ui/thinking-pill.tsx";

interface CallerProps {
  connected: boolean;
  roomName: string | null;
  verifiedPatientId: string | null;
  verifiedPatientName?: string | null;
  callError: string | null;
  onStartCall: () => void;
  onEndCall: () => void;
  onLatencySample: (ms: number) => void;
  onDataEvent: (ev: CallEventItem) => void;
  onAgentStateChange?: (state: string) => void;
  polledEvents: CallEventItem[];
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

interface TranscriptEntry {
  key: string;
  speaker: "caller" | "agent";
  text: string;
  timestampMs: number;
  timeLabel: string;
  isFinal: boolean;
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
): PillViewState {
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
    <div className="voice-stage-subheader">
      <div
        className="lang-marquee-pill"
        aria-label="Supported languages: English, Hindi, Hinglish, Marathi"
      >
        <TextMarquee
          speed={1.4}
          itemHeight={28}
          height={28}
          prefix={<Globe size={13} color="#2dd4bf" aria-hidden="true" />}
          suffix={
            <span style={{ fontSize: 12, fontWeight: 500, color: "var(--muted)" }}>
              Supported
            </span>
          }
        >
          {MULTILINGUAL_LABELS.map((lang) => (
            <span
              key={lang}
              style={{ fontSize: 13, fontWeight: 650, color: "#f8fafc", letterSpacing: "0.01em" }}
            >
              {lang}
            </span>
          ))}
        </TextMarquee>
      </div>
      <span className="lang-marquee-note">Auto-detects language &amp; accents</span>
    </div>
  );
}

export function Caller(props: CallerProps) {
  const [isMobile, setIsMobile] = useState(() => (typeof window !== "undefined" ? window.innerWidth < 768 : false));

  useEffect(() => {
    const onResize = () => setIsMobile(window.innerWidth < 768);
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  if (!props.connected) {
    return (
      <>
        <section className="card voice-stage-card" aria-labelledby="caller-heading">
          <div className="card-header voice-stage-header">
            <div style={{ minWidth: 0, flex: "1 1 115px" }}>
              <h2 id="caller-heading" className="card-title">
                Apex Care Clinic
              </h2>
              <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 2 }}>
                Appointments & Clinic Help
              </div>
            </div>

            <div style={{ marginLeft: "auto", flexShrink: 0 }}>
              <ThinkingPill
                width={isMobile ? 192 : 226}
                height={40}
                label="Ready"
                colors={IDLE_OBSIDIAN_TEAL}
                speed={0.35}
                active={true}
                dots={false}
                shimmer={false}
                aria-label="VeriDesk ready"
              />
            </div>
          </div>

          <LanguageMarqueeRow />

          <div className="call-control-strip desktop-only-control">
            <div style={{ fontSize: 13, color: "var(--muted)", flex: "1 1 200px" }}>
              Tap to speak naturally about bookings, rescheduling, cancellations, or clinic info.
            </div>
            <button
              type="button"
              className="btn primary"
              onClick={props.onStartCall}
              aria-label="Start Voice Call"
            >
              <Phone size={14} aria-hidden="true" /> Start Voice Call
            </button>
          </div>

          {props.callError && (
            <div
              className="event-item"
              role="alert"
              style={{
                borderColor: "rgba(248, 113, 113, 0.55)",
                background: "rgba(127, 29, 29, 0.45)",
                color: "#fecaca",
              }}
            >
              {props.callError}
            </div>
          )}

          <div className="transcript-box" aria-label="Conversation transcript preview">
            <div
              style={{
                margin: "auto",
                textAlign: "center",
                maxWidth: 340,
                color: "var(--subtle)",
                fontSize: 13.5,
                lineHeight: 1.55,
                padding: 16,
              }}
            >
              Your live conversation transcript will appear here once your call starts.
            </div>
          </div>
        </section>

        {/* Thumb-friendly sticky mobile bottom bar (outside backdrop-filter card for native fixed pinning) */}
        <div className="mobile-call-dock" role="region" aria-label="Mobile call controls">
          <button
            type="button"
            className="btn primary mobile-dock-primary"
            onClick={props.onStartCall}
            aria-label="Start Voice Call"
          >
            <Phone size={16} aria-hidden="true" /> Start Voice Call
          </button>
        </div>
      </>
    );
  }

  return <ConnectedCaller {...props} isMobile={isMobile} />;
}

function ConnectedCaller({
  verifiedPatientId,
  verifiedPatientName,
  onEndCall,
  onLatencySample,
  onDataEvent,
  onAgentStateChange,
  polledEvents,
  isMobile,
}: CallerProps & { isMobile: boolean }) {
  const room = useMaybeRoomContext();
  const { state, audioTrack } = useVoiceAssistant();
  const transcriptions = useTranscriptions();
  const micToggle = useTrackToggle({ source: Track.Source.Microphone });
  const [textInput, setTextInput] = useState("");
  const [localTyped, setLocalTyped] = useState<Array<{ key: string; text: string; timestampMs: number }>>([]);

  const transcriptBoxRef = useRef<HTMLDivElement>(null);
  const transcriptEndRef = useRef<HTMLDivElement>(null);
  const segTimestampsRef = useRef<Map<string, number>>(new Map());
  const prevStateRef = useRef<string>(state);
  const turnEndAtRef = useRef<number | null>(null);
  const prevEntriesLenRef = useRef<number>(0);

  useEffect(() => {
    onAgentStateChange?.(state);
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
  }, [state, onLatencySample, onAgentStateChange]);

  useEffect(() => {
    if (!room) return;
    const handler = (payload: Uint8Array, _p: unknown, _kind: unknown, topic?: string) => {
      if (topic !== "veridesk.telemetry") return;
      try {
        const parsed = JSON.parse(new TextDecoder().decode(payload)) as CallEventItem;
        onDataEvent(parsed);
      } catch {
        // ignore malformed packet
      }
    };
    room.on(RoomEvent.DataReceived, handler);
    return () => {
      room.off(RoomEvent.DataReceived, handler);
    };
  }, [room, onDataEvent]);

  const sendTextTurn = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = textInput.trim();
    if (!trimmed || !room) return;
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

  // Merge LiveKit interim/final voice streams, local typed turns, and backend transcript events without duplicates.
  const transcriptEntries = useMemo<TranscriptEntry[]>(() => {
    const streamMap = new Map<string, TranscriptEntry>();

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

      streamMap.set(segKey, {
        key: `stream-${segKey}`,
        speaker,
        text,
        timestampMs: ts,
        timeLabel: formatTimeLabel(ts),
        isFinal,
      });
    }

    const merged: TranscriptEntry[] = Array.from(streamMap.values());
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

    // Show immediately typed local text messages until persisted event arrives.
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
  }, [transcriptions, polledEvents, localTyped]);

  // Smooth auto-scroll to newest turn without jittering on interim updates.
  useEffect(() => {
    const box = transcriptBoxRef.current;
    if (!box) return;
    const addedNew = transcriptEntries.length > prevEntriesLenRef.current;
    const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 140;
    const reduced = typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (addedNew && transcriptEndRef.current) {
      transcriptEndRef.current.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "end" });
    } else if (nearBottom) {
      box.scrollTop = box.scrollHeight;
    }
    prevEntriesLenRef.current = transcriptEntries.length;
  }, [transcriptEntries]);

  const pillState = derivePillState(state, polledEvents, Boolean(audioTrack));
  const micEnabled = micToggle.enabled;

  return (
    <>
      <section className="card voice-stage-card" aria-labelledby="caller-heading">
        {/* Minimalistic Header: Title on Left, Compact ThinkingPill on Top-Right */}
        <div className="card-header voice-stage-header">
          <div style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 0, flex: "1 1 115px" }}>
            <h2 id="caller-heading" className="card-title">
              Apex Care Clinic
            </h2>
            {verifiedPatientId ? (
              <span className="pill green" style={{ alignSelf: "flex-start" }}>
                <ShieldCheck size={12} aria-hidden="true" />
                {verifiedPatientName ?? verifiedPatientId}
              </span>
            ) : (
              <span style={{ fontSize: 12, color: "var(--subtle)" }}>
                Live voice call active
              </span>
            )}
          </div>

          <div style={{ marginLeft: "auto", flexShrink: 0 }}>
            <ThinkingPill
              width={isMobile ? 192 : 226}
              height={40}
              label={pillState.label}
              colors={pillState.colors}
              speed={pillState.speed}
              active={pillState.active}
              dots={pillState.dots}
              shimmer={pillState.shimmer}
              aria-label={pillState.ariaLabel}
            />
          </div>
        </div>

        <LanguageMarqueeRow />

        {/* Desktop inline control strip */}
        <div className="call-control-strip desktop-only-control">
          <div className="call-wave-box" aria-label="Voice wave display">
            {audioTrack ? (
              <BarVisualizer state={state} barCount={11} trackRef={audioTrack} style={{ height: 28, width: "100%" }} />
            ) : (
              <span style={{ color: "var(--subtle)", fontSize: 12.5 }}>Connecting clinic voice assistant…</span>
            )}
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <button
              type="button"
              className="btn subtle"
              onClick={() => void micToggle.toggle()}
              disabled={micToggle.pending}
              aria-pressed={!micEnabled}
              aria-label={micEnabled ? "Mute microphone" : "Unmute microphone"}
            >
              {micEnabled ? <Mic size={14} color="#2dd4bf" aria-hidden="true" /> : <MicOff size={14} color="#f87171" aria-hidden="true" />}
              {micEnabled ? "Mute" : "Muted"}
            </button>

            <button type="button" className="btn danger" onClick={onEndCall} aria-label="End Call">
              <PhoneOff size={14} aria-hidden="true" /> End Call
            </button>
          </div>
        </div>

        {/* Primary Live Conversation Transcript */}
        <div
          ref={transcriptBoxRef}
          className="transcript-box"
          role="log"
          aria-live="polite"
          aria-label="Live conversation transcript"
        >
          {transcriptEntries.length === 0 ? (
            <div
              style={{
                margin: "auto",
                textAlign: "center",
                maxWidth: 320,
                color: "var(--subtle)",
                fontSize: 13.5,
                lineHeight: 1.5,
              }}
            >
              Listening… say hello or ask to book, reschedule, cancel, or check clinic hours.
            </div>
          ) : (
            transcriptEntries.map((entry) => (
              <div
                key={entry.key}
                className={`transcript-bubble ${entry.speaker === "caller" ? "caller" : "agent"}`}
                style={{ opacity: entry.isFinal ? 1 : 0.85 }}
              >
                <div className="transcript-meta">
                  <strong style={{ color: entry.speaker === "agent" ? "#5eead4" : "#7dd3fc" }}>
                    {entry.speaker === "agent" ? "VeriDesk" : "You"}
                  </strong>
                  <span style={{ color: "var(--subtle)" }}>
                    {!entry.isFinal ? "Live… · " : ""}
                    {entry.timeLabel}
                  </span>
                </div>
                <div>{entry.text}</div>
              </div>
            ))
          )}
          <div ref={transcriptEndRef} aria-hidden="true" style={{ height: 1, flexShrink: 0 }} />
        </div>

        <form onSubmit={sendTextTurn} style={{ display: "flex", gap: 8, minWidth: 0 }}>
          <input
            className="input"
            style={{ flex: 1, minWidth: 0 }}
            aria-label="Type a message instead of speaking"
            placeholder="Type a message instead..."
            value={textInput}
            onChange={(e) => setTextInput(e.target.value)}
          />
          <button
            className="btn primary"
            type="submit"
            disabled={!textInput.trim()}
            aria-label="Send message"
            style={{ minHeight: 44, flexShrink: 0 }}
          >
            <Send size={14} aria-hidden="true" /> Send
          </button>
        </form>
      </section>

      {/* Thumb-friendly sticky mobile bottom bar while in call (outside backdrop-filter card) */}
      <div className="mobile-call-dock" role="region" aria-label="Mobile active call controls">
        <div className="mobile-dock-wave" aria-hidden="true">
          {audioTrack ? (
            <BarVisualizer state={state} barCount={7} trackRef={audioTrack} style={{ height: 24, width: "100%" }} />
          ) : (
            <span style={{ fontSize: 12, color: "var(--subtle)" }}>Connecting…</span>
          )}
        </div>

        <button
          type="button"
          className="btn subtle mobile-dock-btn"
          onClick={() => void micToggle.toggle()}
          disabled={micToggle.pending}
          aria-pressed={!micEnabled}
          aria-label={micEnabled ? "Mute microphone" : "Unmute microphone"}
        >
          {micEnabled ? <Mic size={16} color="#2dd4bf" aria-hidden="true" /> : <MicOff size={16} color="#f87171" aria-hidden="true" />}
          {micEnabled ? "Mute" : "Muted"}
        </button>

        <button
          type="button"
          className="btn danger mobile-dock-btn"
          onClick={onEndCall}
          aria-label="End Call"
        >
          <PhoneOff size={16} aria-hidden="true" /> End Call
        </button>
      </div>
    </>
  );
}
