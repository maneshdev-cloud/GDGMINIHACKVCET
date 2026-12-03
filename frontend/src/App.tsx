import { useCallback, useEffect, useState } from "react";
import { LiveKitRoom, RoomAudioRenderer, StartAudio } from "@livekit/components-react";
import { ShieldCheck, Phone, Cpu, Database } from "lucide-react";
import { Caller } from "./components/Caller.tsx";
import { Ledger } from "./components/Ledger.tsx";
import { Operator } from "./components/Operator.tsx";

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

export default function App() {
  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [sessionToken, setSessionToken] = useState<string | null>(null);
  const [sessionDetail, setSessionDetail] = useState<SessionDetail | null>(null);
  const [livekitConn, setLivekitConn] = useState<{ url: string; token: string; roomName: string } | null>(null);
  const [operatorConn, setOperatorConn] = useState<{ url: string; token: string; roomName: string } | null>(null);
  const [clientLatencies, setClientLatencies] = useState<number[]>([]);
  const [callError, setCallError] = useState<string | null>(null);
  const [liveEvents, setLiveEvents] = useState<CallEventItem[]>([]);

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

  const startCall = async () => {
    setCallError(null);
    setLiveEvents([]);
    setClientLatencies([]);
    try {
      const res = await fetch("/api/call/start", { method: "POST" });
      const data = await res.json();
      if (!res.ok) {
        setCallError(data.detail || "Failed to create LiveKit session.");
        return;
      }
      setSessionToken(data.session_token);
      if (data.token && data.url) {
        setLivekitConn({ url: data.url, token: data.token, roomName: data.room_name });
      } else {
        setCallError(data.warning || "LiveKit credentials are not configured in .env yet.");
      }
      fetchOverview();
    } catch (err) {
      setCallError(err instanceof Error ? err.message : "Failed to reach backend.");
    }
  };

  const endCall = () => {
    setLivekitConn(null);
  };

  const handleDataEvent = useCallback((ev: CallEventItem) => {
    setLiveEvents((prev) => {
      if (prev.some((x) => x.id === ev.id && x.ts_iso === ev.ts_iso && x.event_type === ev.event_type)) {
        return prev;
      }
      return [...prev, ev];
    });
  }, []);

  const mergedEvents = sessionDetail?.events?.length ? sessionDetail.events : liveEvents;

  return (
    <div>
      <header className="topbar">
        <div className="brand">
          <ShieldCheck size={22} color="#7dd3fc" aria-hidden="true" />
          <div>
            <h1 style={{ fontWeight: 700, fontSize: 16, margin: 0 }}>VeriDesk · Apex Care Clinic</h1>
            <div style={{ fontSize: 12, color: "#b6c4d8" }}>
              Proof-Before-Promise Voice Concierge · MCP + SQLite WAL + LiveKit BYOK
            </div>
          </div>
          <span className="brand-badge">0 False Confirmations</span>
          <span className="pill green">Ready to Call</span>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <span className="pill blue">
            <Phone size={12} aria-hidden="true" /> Speech: {overview?.providers.speech_provider ?? "deepgram"}
          </span>
          <span className="pill blue">
            <Cpu size={12} aria-hidden="true" /> LLM: {overview?.providers.llm_provider ?? "google"}
          </span>
          <span className="pill">
            <Database size={12} aria-hidden="true" /> Config: {overview?.active_config_version ?? "v1"}
          </span>
          {sessionToken && <span className="pill">Session: {sessionToken.slice(0, 12)}</span>}
        </div>
      </header>

      <main className="grid-3">
        {/* Panel 1: Live WebRTC Caller */}
        {livekitConn ? (
          <LiveKitRoom
            serverUrl={livekitConn.url}
            token={livekitConn.token}
            connect={true}
            audio={true}
            video={false}
            onDisconnected={() => setLivekitConn(null)}
            style={{ display: "contents" }}
          >
            <RoomAudioRenderer />
            <StartAudio label="Enable Speaker Audio" />
            <Caller
              connected={true}
              roomName={livekitConn.roomName}
              verifiedPatientId={sessionDetail?.session.verified_patient_id ?? null}
              callError={callError}
              onStartCall={startCall}
              onEndCall={endCall}
              onLatencySample={(ms) => setClientLatencies((prev) => [...prev, ms])}
              onDataEvent={handleDataEvent}
              polledEvents={mergedEvents}
            />
          </LiveKitRoom>
        ) : (
          <Caller
            connected={false}
            roomName={null}
            verifiedPatientId={sessionDetail?.session.verified_patient_id ?? null}
            callError={callError}
            onStartCall={startCall}
            onEndCall={endCall}
            onLatencySample={() => {}}
            onDataEvent={() => {}}
            polledEvents={mergedEvents}
          />
        )}

        {/* Panel 2: Live Action Ledger, DB Truth & Cost/Latency Metrics */}
        <Ledger
          sessionDetail={sessionDetail}
          events={mergedEvents}
          overview={overview}
          clientLatencies={clientLatencies}
        />

        {/* Panel 3: Operator Console, Chaos Injection & Self-Improving Approval */}
        <Operator
          overview={overview}
          onRefresh={() => {
            fetchOverview();
            fetchSession();
          }}
          onJoinAsOperator={(url, token, roomName) => setOperatorConn({ url, token, roomName })}
        />
      </main>

      {operatorConn && (
        <div
          style={{
            position: "fixed",
            bottom: 16,
            right: 16,
            background: "#121826",
            border: "1px solid #22c55e",
            borderRadius: 10,
            padding: 12,
            zIndex: 40,
            display: "flex",
            alignItems: "center",
            gap: 10,
          }}
        >
          <LiveKitRoom
            serverUrl={operatorConn.url}
            token={operatorConn.token}
            connect={true}
            audio={true}
            video={false}
            onDisconnected={() => setOperatorConn(null)}
          >
            <RoomAudioRenderer />
            <span className="pill green">Operator Audio Connected ({operatorConn.roomName})</span>
            <button className="btn danger" onClick={() => setOperatorConn(null)}>
              Leave Handoff Room
            </button>
          </LiveKitRoom>
        </div>
      )}
    </div>
  );
}
