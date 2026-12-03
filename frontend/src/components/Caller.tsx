import { useEffect, useRef, useState } from "react";
import {
  BarVisualizer,
  VoiceAssistantControlBar,
  useMaybeRoomContext,
  useTranscriptions,
  useVoiceAssistant,
} from "@livekit/components-react";
import { RoomEvent } from "livekit-client";
import { Copy, Check, Mic, MicOff, PhoneCall, PhoneOff, Send, UserCheck, UserX } from "lucide-react";
import type { CallEventItem } from "../App.tsx";

interface CallerProps {
  connected: boolean;
  roomName: string | null;
  verifiedPatientId: string | null;
  callError: string | null;
  onStartCall: () => void;
  onEndCall: () => void;
  onLatencySample: (ms: number) => void;
  onDataEvent: (ev: CallEventItem) => void;
  polledEvents: CallEventItem[];
}

const SYNTHETIC_CALLERS = [
  { id: "PAT-101", name: "Aarav Kulkarni", phone: "9820111222", pin: "1234", note: "Has APT-1001" },
  { id: "PAT-102", name: "Sneha Patil", phone: "9820333444", pin: "5678", note: "Has APT-1002" },
  { id: "PAT-103", name: "Vikram Joshi", phone: "9820555666", pin: "9999", note: "Clean slate" },
];

function SyntheticCallerStrip() {
  const [selectedId, setSelectedId] = useState("PAT-101");
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const selected = SYNTHETIC_CALLERS.find((c) => c.id === selectedId) ?? SYNTHETIC_CALLERS[0];

  const selectAndCopy = async (caller: (typeof SYNTHETIC_CALLERS)[number]) => {
    setSelectedId(caller.id);
    try {
      await navigator.clipboard.writeText(`My phone is ${caller.phone} and PIN is ${caller.pin}`);
      setCopiedId(caller.id);
      setTimeout(() => setCopiedId((prev) => (prev === caller.id ? null : prev)), 1600);
    } catch {
      // Clipboard unavailable in insecure contexts
    }
  };

  return (
    <div className="event-item" style={{ fontSize: 12 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
        <strong>Ready-to-Call Synthetic Reference</strong>
        <span style={{ color: "var(--muted)", fontSize: 11 }}>Click chip to select & copy</span>
      </div>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 6 }}>
        {SYNTHETIC_CALLERS.map((c) => (
          <button
            key={c.id}
            type="button"
            className={`chip-btn ${selectedId === c.id ? "active" : ""}`}
            aria-label={`Select synthetic caller ${c.name}, ${c.id}, PIN ${c.pin}`}
            onClick={() => selectAndCopy(c)}
          >
            {copiedId === c.id ? <Check size={12} aria-hidden="true" /> : <Copy size={12} aria-hidden="true" />}
            {c.id} · PIN: {c.pin}
          </button>
        ))}
      </div>
      <div style={{ marginTop: 6, color: "var(--muted)" }} aria-live="polite">
        Active Demo Identity: <strong style={{ color: "var(--text)" }}>{selected.name}</strong> · Phone{" "}
        <code>{selected.phone}</code> · PIN <code>{selected.pin}</code> ({selected.note})
        {copiedId === selected.id && <span style={{ color: "var(--green)", marginLeft: 6 }}>Copied!</span>}
      </div>
    </div>
  );
}

export function Caller(props: CallerProps) {
  if (!props.connected) {
    return (
      <section className="card" aria-labelledby="caller-heading">
        <div className="card-header">
          <h2 id="caller-heading" className="card-title">
            <MicOff size={16} color="#b6c4d8" aria-hidden="true" /> Caller WebRTC Console
          </h2>
          <span className="pill green">Ready</span>
        </div>

        <div style={{ color: "var(--muted)", fontSize: 13, lineHeight: 1.55 }}>
          Connect via browser WebRTC to talk with <strong style={{ color: "var(--text)" }}>VeriDesk (Apex Care Clinic)</strong>.
          Use headphones so speaker output does not falsely trigger barge-in.
        </div>

        <SyntheticCallerStrip />

        {props.callError && (
          <div className="event-item" role="alert" style={{ borderColor: "#fca5a5", color: "#fecaca" }}>
            {props.callError}
          </div>
        )}

        <button
          type="button"
          className="btn primary"
          onClick={props.onStartCall}
          style={{ marginTop: "auto" }}
          aria-label="Start Live Voice Call"
        >
          <PhoneCall size={15} aria-hidden="true" /> Start Live Voice Call
        </button>
      </section>
    );
  }

  return <ConnectedCaller {...props} />;
}

function deriveLiveStatus(
  agentState: string,
  events: CallEventItem[],
): { label: string; tone: "green" | "amber" | "blue" | "" } {
  const maxTurnId = events.reduce((max, ev) => (ev.turn_id > max ? ev.turn_id : max), -1);
  const turnEvents = maxTurnId >= 0 ? events.filter((ev) => ev.turn_id === maxTurnId) : [];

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

  if (hasTurnDbReceipt) {
    return { label: "Booking verified", tone: "green" };
  }

  const stateChanges = turnEvents.filter((ev) => ev.event_type === "state_change");
  const latestStateChange = stateChanges.length ? stateChanges[stateChanges.length - 1] : null;
  const toolResults = turnEvents.filter((ev) => ev.event_type === "tool_result");
  const latestToolEv = toolResults.length ? toolResults[toolResults.length - 1] : null;
  const latestToolOutput = (latestToolEv?.payload?.output ?? {}) as Record<string, unknown>;
  const latestEvent = turnEvents.length ? turnEvents[turnEvents.length - 1] : null;

  if (
    latestStateChange?.payload?.state === "UNKNOWN" ||
    latestToolOutput.error === "TIMEOUT_UNKNOWN" ||
    latestEvent?.event_type === "timeout_unknown"
  ) {
    return { label: "Verifying transaction status...", tone: "amber" };
  }

  if (agentState === "thinking") {
    const toolName = String(latestToolEv?.payload?.tool ?? "");
    if (toolName === "list_available_slots") {
      return { label: "Checking available slots...", tone: "blue" };
    }
    if (toolName === "search_business_facts") {
      return { label: "Checking clinic info...", tone: "blue" };
    }
    if (
      toolName === "book_appointment" ||
      toolName === "reschedule_appointment" ||
      toolName === "cancel_appointment"
    ) {
      return { label: "Confirming with clinic database...", tone: "amber" };
    }
    if (toolName === "get_operation_status") {
      return { label: "Verifying transaction status...", tone: "amber" };
    }
    return { label: "Understanding your request...", tone: "amber" };
  }

  if (agentState === "listening") {
    return { label: "VeriDesk is listening...", tone: "blue" };
  }

  if (agentState === "speaking") {
    return { label: "VeriDesk is responding...", tone: "blue" };
  }

  return { label: "Connected — ready when you speak...", tone: "" };
}

function ConnectedCaller({
  roomName,
  verifiedPatientId,
  onEndCall,
  onLatencySample,
  onDataEvent,
  polledEvents,
}: CallerProps) {
  const room = useMaybeRoomContext();
  const { state, audioTrack } = useVoiceAssistant();
  const transcriptions = useTranscriptions();
  const [textInput, setTextInput] = useState("");
  const [bargeInFlash, setBargeInFlash] = useState(false);
  const [lastFirstAudioMs, setLastFirstAudioMs] = useState<number | null>(null);

  const prevStateRef = useRef<string>(state);
  const turnEndAtRef = useRef<number | null>(null);

  useEffect(() => {
    const prev = prevStateRef.current;
    if (prev === "listening" && state === "thinking") {
      turnEndAtRef.current = performance.now();
    } else if (prev === "thinking" && state === "speaking" && turnEndAtRef.current !== null) {
      const elapsed = Math.round(performance.now() - turnEndAtRef.current);
      if (elapsed > 20 && elapsed < 30000) {
        setLastFirstAudioMs(elapsed);
        onLatencySample(elapsed);
      }
      turnEndAtRef.current = null;
    } else if (prev === "speaking" && state === "listening") {
      setBargeInFlash(true);
      const t = setTimeout(() => setBargeInFlash(false), 1800);
      prevStateRef.current = state;
      return () => clearTimeout(t);
    }
    prevStateRef.current = state;
  }, [state, onLatencySample]);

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
    turnEndAtRef.current = performance.now();
    await room.localParticipant.sendText(trimmed, { topic: "lk.chat" });
    setTextInput("");
  };

  const stateColor =
    state === "speaking" ? "green" : state === "thinking" ? "amber" : state === "listening" ? "blue" : "";

  const liveStatus = deriveLiveStatus(state, polledEvents);
  const statusBorder =
    liveStatus.tone === "green" ? "#86efac" : liveStatus.tone === "amber" ? "#fcd34d" : "#7dd3fc";
  const statusText =
    liveStatus.tone === "green" ? "#bbf7d0" : liveStatus.tone === "amber" ? "#fde68a" : "#bae6fd";

  const transcriptEvents = polledEvents.filter((ev) => ev.event_type === "transcript");

  return (
    <section className="card" aria-labelledby="caller-heading">
      <div className="card-header">
        <h2 id="caller-heading" className="card-title">
          <Mic size={16} color="#86efac" aria-hidden="true" /> Live Call · {roomName}
        </h2>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          <span className={`pill ${stateColor}`}>Agent: {state}</span>
          {lastFirstAudioMs !== null && <span className="pill blue">First Audio: {lastFirstAudioMs} ms</span>}
          {bargeInFlash && <span className="pill amber">Barge-In Detected</span>}
          {verifiedPatientId ? (
            <span className="pill green">
              <UserCheck size={11} aria-hidden="true" /> Verified ({verifiedPatientId})
            </span>
          ) : (
            <span className="pill">
              <UserX size={11} aria-hidden="true" /> Unverified
            </span>
          )}
        </div>
      </div>

      <div
        className="event-item"
        aria-live="polite"
        aria-label="Current turn status"
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          borderColor: statusBorder,
          background: "#0f172a",
          color: "#f8fafc",
          fontWeight: 600,
        }}
      >
        <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
          <span
            aria-hidden="true"
            style={{
              width: 9,
              height: 9,
              borderRadius: "999px",
              background: statusBorder,
              display: "inline-block",
              flexShrink: 0,
            }}
          />
          <span style={{ color: statusText }}>{liveStatus.label}</span>
        </span>
      </div>

      <SyntheticCallerStrip />

      <div
        style={{
          background: "#0b0f17",
          border: "1px solid var(--border)",
          borderRadius: 10,
          padding: 12,
          height: 76,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
        }}
        aria-label="Agent audio waveform"
      >
        {audioTrack ? (
          <BarVisualizer state={state} barCount={15} trackRef={audioTrack} style={{ height: 50, width: "100%" }} />
        ) : (
          <span style={{ color: "var(--muted)", fontSize: 12 }}>Waiting for agent audio stream...</span>
        )}
      </div>

      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <VoiceAssistantControlBar controls={{ leave: false }} />
        <button type="button" className="btn danger" onClick={onEndCall} aria-label="End live voice call">
          <PhoneOff size={14} aria-hidden="true" /> End Call
        </button>
      </div>

      <div
        className="scroll-box"
        role="log"
        aria-live="polite"
        aria-label="Live conversation transcript"
      >
        {transcriptions.length > 0
          ? transcriptions.map((t, idx) => {
              const isAgent = t.participantInfo.identity.includes("agent") || t.participantInfo.identity.includes("concierge");
              return (
                <div
                  key={`${t.streamInfo.id}-${idx}`}
                  className="event-item"
                  style={{ borderColor: isAgent ? "var(--border)" : "#38bdf8" }}
                >
                  <strong style={{ color: isAgent ? "#7dd3fc" : "#86efac" }}>
                    {isAgent ? "VeriDesk" : "Caller"}:
                  </strong>{" "}
                  {t.text}
                </div>
              );
            })
          : transcriptEvents.map((ev) => (
              <div key={ev.id} className="event-item">
                <strong style={{ color: ev.payload.role === "assistant" ? "#7dd3fc" : "#86efac" }}>
                  {ev.payload.role === "assistant" ? "VeriDesk" : "Caller"}:
                </strong>{" "}
                {String(ev.payload.text ?? "")}
              </div>
            ))}
      </div>

      <form onSubmit={sendTextTurn} style={{ display: "flex", gap: 8 }}>
        <input
          className="input"
          style={{ flex: 1 }}
          aria-label="Optional quiet-room text message"
          placeholder="Optional quiet-room text message (uses same pipeline)..."
          value={textInput}
          onChange={(e) => setTextInput(e.target.value)}
        />
        <button
          className="btn primary"
          type="submit"
          disabled={!textInput.trim()}
          aria-label="Send text message"
        >
          <Send size={14} aria-hidden="true" /> Send
        </button>
      </form>
    </section>
  );
}
