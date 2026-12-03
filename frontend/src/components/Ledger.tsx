import { useEffect, useRef, useState } from "react";
import { Activity, Calendar, CheckCircle2, Clock, AlertCircle, ShieldAlert } from "lucide-react";
import type { AppointmentItem, CallEventItem } from "../App.tsx";
import { Loader } from "./ui/loader.tsx";

interface LedgerProps {
  connected: boolean;
  agentVoiceState: string;
  verifiedPatientId: string | null;
  verifiedPatientName?: string | null;
  pendingHandoffCount: number;
  events: CallEventItem[];
  appointments: AppointmentItem[];
}

interface ActionRow {
  key: string;
  title: string;
  detail: string;
  badgeText: string;
  badgeTone: "green" | "amber" | "red" | "blue" | "";
  timeLabel: string;
  kind: "completed" | "pending" | "alert" | "info";
  isLive?: boolean;
}

function deriveCurrentStatus(
  connected: boolean,
  agentVoiceState: string,
  events: CallEventItem[],
  pendingHandoffCount: number,
): {
  title: string;
  subtitle: string;
  badgeText: string;
  toneClass: string;
  orbColor: string;
  orbShape: "sphere" | "ripple";
  speed: number;
  isLivePulse: boolean;
} {
  if (!connected) {
    return {
      title: "Ready for your call",
      subtitle: "Start a voice call to book, reschedule, cancel, or ask clinic questions.",
      badgeText: "Ready",
      toneClass: "",
      orbColor: "#64748b",
      orbShape: "sphere",
      speed: 0.4,
      isLivePulse: false,
    };
  }

  const maxTurnId = events.reduce((max, ev) => (ev.turn_id > max ? ev.turn_id : max), -1);
  const turnEvents = maxTurnId >= 0 ? events.filter((ev) => ev.turn_id === maxTurnId) : [];

  const verifiedReceipt = turnEvents.find((ev) => {
    if (ev.event_type === "tool_result") {
      const out = (ev.payload?.output ?? {}) as Record<string, unknown>;
      return (
        out.db_verified === true &&
        (out.operation === "book" || out.operation === "reschedule" || out.operation === "cancel" || out.committed === true)
      );
    }
    return (ev.event_type === "db_verified" || ev.event_type === "reconciled") && ev.payload?.db_verified === true;
  });

  if (verifiedReceipt && agentVoiceState !== "listening") {
    const out = (
      verifiedReceipt.event_type === "tool_result" ? verifiedReceipt.payload?.output : verifiedReceipt.payload
    ) as Record<string, unknown>;
    const bookingRef = out?.booking_id ? ` (${String(out.booking_id)})` : "";
    const op = String(out?.operation ?? "");
    const msg =
      op === "cancel"
        ? `Cancellation saved in clinic records${bookingRef}.`
        : op === "reschedule"
          ? `Updated appointment confirmed${bookingRef}.`
          : `Appointment confirmed in clinic records${bookingRef}.`;
    return {
      title: "Booking verified",
      subtitle: msg,
      badgeText: "Completed",
      toneClass: "green",
      orbColor: "#10b981",
      orbShape: "sphere",
      speed: 0.9,
      isLivePulse: false,
    };
  }

  const stateChanges = turnEvents.filter((ev) => ev.event_type === "state_change");
  const latestStateChange = stateChanges.length ? stateChanges[stateChanges.length - 1] : null;
  const toolResults = turnEvents.filter((ev) => ev.event_type === "tool_result");
  const latestToolEv = toolResults.length ? toolResults[toolResults.length - 1] : null;
  const latestToolOut = (latestToolEv?.payload?.output ?? {}) as Record<string, unknown>;
  const latestEvent = turnEvents.length ? turnEvents[turnEvents.length - 1] : null;

  if (
    latestToolOut.error === "SLOT_TAKEN" ||
    latestStateChange?.payload?.error === "SLOT_TAKEN" ||
    latestEvent?.event_type === "slot_conflict"
  ) {
    return {
      title: "Finding alternative slots…",
      subtitle: "Requested slot was just booked; retrieving open alternatives.",
      badgeText: "Recovering",
      toneClass: "amber",
      orbColor: "#f59e0b",
      orbShape: "ripple",
      speed: 1.4,
      isLivePulse: true,
    };
  }

  if (
    latestEvent?.event_type === "escalation_needed" ||
    latestEvent?.event_type === "llm_error" ||
    (latestEvent?.event_type === "llm_timeout" && latestEvent.payload?.giving_up === true)
  ) {
    return {
      title: "Reconnecting clinic assistant…",
      subtitle: "System response was delayed; switching to safe fallback.",
      badgeText: "Recovering",
      toneClass: "amber",
      orbColor: "#f59e0b",
      orbShape: "ripple",
      speed: 1.5,
      isLivePulse: true,
    };
  }

  if (
    latestStateChange?.payload?.state === "UNKNOWN" ||
    latestToolOut.error === "TIMEOUT_UNKNOWN" ||
    latestEvent?.event_type === "timeout_unknown" ||
    latestEvent?.event_type === "llm_timeout"
  ) {
    return {
      title: "Verifying saved status…",
      subtitle: "Confirming with clinic database before giving an answer.",
      badgeText: "Verifying",
      toneClass: "amber",
      orbColor: "#f59e0b",
      orbShape: "ripple",
      speed: 1.3,
      isLivePulse: true,
    };
  }

  if (pendingHandoffCount > 0) {
    return {
      title: "Waiting for clinic desk operator…",
      subtitle: "Your call summary has been forwarded for human assistance.",
      badgeText: "Pending",
      toneClass: "amber",
      orbColor: "#f59e0b",
      orbShape: "ripple",
      speed: 1.15,
      isLivePulse: true,
    };
  }

  if (agentVoiceState === "thinking") {
    const toolName = String(latestToolEv?.payload?.tool ?? "");
    if (toolName === "list_available_slots") {
      return {
        title: "Searching available slots…",
        subtitle: "Checking open doctor timings matching your request.",
        badgeText: "In Progress",
        toneClass: "blue",
        orbColor: "#38bdf8",
        orbShape: "sphere",
        speed: 1.4,
        isLivePulse: true,
      };
    }
    if (toolName === "search_business_facts") {
      return {
        title: "Checking clinic info…",
        subtitle: "Looking up verified clinic hours, fees, and policies.",
        badgeText: "In Progress",
        toneClass: "blue",
        orbColor: "#38bdf8",
        orbShape: "sphere",
        speed: 1.3,
        isLivePulse: true,
      };
    }
    if (toolName === "book_appointment") {
      return {
        title: "Booking your appointment…",
        subtitle: "Reserving slot and verifying database confirmation.",
        badgeText: "In Progress",
        toneClass: "amber",
        orbColor: "#f59e0b",
        orbShape: "sphere",
        speed: 1.3,
        isLivePulse: true,
      };
    }
    if (toolName === "reschedule_appointment") {
      return {
        title: "Updating your booking…",
        subtitle: "Moving your booking safely without losing your current slot.",
        badgeText: "In Progress",
        toneClass: "amber",
        orbColor: "#f59e0b",
        orbShape: "sphere",
        speed: 1.3,
        isLivePulse: true,
      };
    }
    if (toolName === "cancel_appointment") {
      return {
        title: "Cancelling appointment…",
        subtitle: "Updating your booking status in clinic records.",
        badgeText: "In Progress",
        toneClass: "amber",
        orbColor: "#f59e0b",
        orbShape: "sphere",
        speed: 1.3,
        isLivePulse: true,
      };
    }
    return {
      title: "Understanding your request…",
      subtitle: "Checking clinic schedule and patient details.",
      badgeText: "In Progress",
      toneClass: "blue",
      orbColor: "#38bdf8",
      orbShape: "sphere",
      speed: 1.2,
      isLivePulse: true,
    };
  }

  if (
    latestStateChange?.payload?.state === "PROPOSED" ||
    latestToolOut.error === "CONFIRMATION_REQUIRED"
  ) {
    return {
      title: "Waiting for your confirmation…",
      subtitle: "Tell VeriDesk which slot you want to confirm.",
      badgeText: "Pending",
      toneClass: "amber",
      orbColor: "#f59e0b",
      orbShape: "ripple",
      speed: 1.1,
      isLivePulse: true,
    };
  }

  if (agentVoiceState === "listening") {
    return {
      title: "VeriDesk is listening",
      subtitle: "Speak whenever you're ready.",
      badgeText: "Listening",
      toneClass: "green",
      orbColor: "#10b981",
      orbShape: "sphere",
      speed: 1.0,
      isLivePulse: true,
    };
  }

  if (agentVoiceState === "speaking") {
    return {
      title: "VeriDesk is speaking",
      subtitle: "You can interrupt naturally at any time.",
      badgeText: "Active",
      toneClass: "blue",
      orbColor: "#10b981",
      orbShape: "sphere",
      speed: 1.0,
      isLivePulse: false,
    };
  }

  return {
    title: "Connected to Apex Care Clinic",
    subtitle: "Call audio active.",
    badgeText: "Connected",
    toneClass: "green",
    orbColor: "#10b981",
    orbShape: "sphere",
    speed: 1.0,
    isLivePulse: false,
  };
}

function buildActionResults(events: CallEventItem[]): ActionRow[] {
  const rows: ActionRow[] = [];
  const coveredDbTurns = new Set<string>();

  for (const ev of events) {
    if (ev.event_type === "tool_result") {
      const tool = String(ev.payload?.tool ?? "");
      if (
        tool === "book_appointment" ||
        tool === "reschedule_appointment" ||
        tool === "cancel_appointment" ||
        tool === "get_operation_status"
      ) {
        coveredDbTurns.add(`${ev.turn_id}-${tool}`);
      }
    }
  }

  for (const ev of events) {
    const timeLabel = ev.ts_iso?.slice(11, 19) || "";
    const p = ev.payload ?? {};

    if (ev.event_type === "tool_result") {
      const tool = String(p.tool ?? "");
      const out = (p.output ?? {}) as Record<string, unknown>;
      const bookingId = out.booking_id ? String(out.booking_id) : "";
      const doctor = out.doctor_name ? String(out.doctor_name) : "";
      const when = [out.date_label, out.time_label].filter(Boolean).map(String).join(" at ");

      if (tool === "verify_caller") {
        if (out.verified === true) {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: `Action Completed: Identity verified for ${String(out.patient_name ?? out.patient_id ?? "caller")}`,
            detail: "Your bookings are now unlocked for this call.",
            badgeText: "Completed",
            badgeTone: "green",
            timeLabel,
            kind: "completed",
          });
        } else {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Verification could not be completed",
            detail: String(out.message ?? "Phone number or PIN did not match."),
            badgeText: "Notice",
            badgeTone: "amber",
            timeLabel,
            kind: "alert",
          });
        }
        continue;
      }

      if (tool === "list_available_slots") {
        const slots = Array.isArray(out.slots) ? out.slots : [];
        rows.push({
          key: `act-${ev.id}-${ev.turn_id}`,
          title: slots.length > 0 ? `Found ${slots.length} available appointment slot(s)` : "No open slots matched that time",
          detail: slots.length > 0 ? "Waiting for your confirmation on which slot to pick." : String(out.message ?? "Try another day or doctor."),
          badgeText: slots.length > 0 ? "Pending" : "Notice",
          badgeTone: slots.length > 0 ? "blue" : "amber",
          timeLabel,
          kind: slots.length > 0 ? "pending" : "alert",
          isLive: slots.length > 0,
        });
        continue;
      }

      if (tool === "search_business_facts") {
        const matched = out.matched !== false && (Array.isArray(out.facts) ? out.facts.length > 0 : Boolean(out.answer || out.facts));
        rows.push({
          key: `act-${ev.id}-${ev.turn_id}`,
          title: matched ? "Checked verified clinic information" : "Clinic detail not found in verified records",
          detail: matched ? "Details shared accurately from clinic knowledge base." : "No speculative answer given.",
          badgeText: matched ? "Checked" : "Not in KB",
          badgeTone: matched ? "blue" : "",
          timeLabel,
          kind: "info",
        });
        continue;
      }

      if (tool === "book_appointment") {
        if (out.db_verified === true) {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: `Action Completed: Appointment booked${doctor ? ` with ${doctor}` : ""}`,
            detail: [when, bookingId ? `Ref ${bookingId}` : ""].filter(Boolean).join(" · "),
            badgeText: "Completed",
            badgeTone: "green",
            timeLabel,
            kind: "completed",
          });
        } else if (out.error === "SLOT_TAKEN") {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Requested slot was just taken — finding alternatives",
            detail: "Alternative available slots offered instead.",
            badgeText: "Recovering",
            badgeTone: "amber",
            timeLabel,
            kind: "alert",
            isLive: true,
          });
        } else if (out.error === "CONFIRMATION_REQUIRED") {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Waiting for your confirmation to book",
            detail: "VeriDesk will save only after you confirm.",
            badgeText: "Pending",
            badgeTone: "amber",
            timeLabel,
            kind: "pending",
            isLive: true,
          });
        } else if (out.error === "TIMEOUT_UNKNOWN") {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Delayed save response — verifying saved status",
            detail: "Checking clinic records before confirming.",
            badgeText: "Verifying",
            badgeTone: "amber",
            timeLabel,
            kind: "pending",
            isLive: true,
          });
        } else {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Appointment not booked",
            detail: String(out.message ?? "Could not save booking."),
            badgeText: "Blocked",
            badgeTone: "red",
            timeLabel,
            kind: "alert",
          });
        }
        continue;
      }

      if (tool === "reschedule_appointment") {
        if (out.db_verified === true) {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: `Action Completed: Appointment rescheduled${doctor ? ` with ${doctor}` : ""}`,
            detail: [when, bookingId ? `Ref ${bookingId}` : ""].filter(Boolean).join(" · "),
            badgeText: "Completed",
            badgeTone: "green",
            timeLabel,
            kind: "completed",
          });
        } else if (out.error === "CONFIRMATION_REQUIRED") {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Waiting for your confirmation to reschedule",
            detail: "Your existing booking stays safe until confirmed.",
            badgeText: "Pending",
            badgeTone: "amber",
            timeLabel,
            kind: "pending",
            isLive: true,
          });
        } else if (out.error === "TIMEOUT_UNKNOWN") {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Delayed update response — verifying saved status",
            detail: "Checking clinic records before confirming.",
            badgeText: "Verifying",
            badgeTone: "amber",
            timeLabel,
            kind: "pending",
            isLive: true,
          });
        } else {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Appointment unchanged",
            detail: String(out.message ?? "Requested slot unavailable; old booking preserved."),
            badgeText: "Unchanged",
            badgeTone: "amber",
            timeLabel,
            kind: "alert",
          });
        }
        continue;
      }

      if (tool === "cancel_appointment") {
        if (out.db_verified === true) {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: `Action Completed: Appointment cancelled${bookingId ? ` (${bookingId})` : ""}`,
            detail: [doctor, when].filter(Boolean).join(" · ") || "Saved in clinic records.",
            badgeText: "Completed",
            badgeTone: "green",
            timeLabel,
            kind: "completed",
          });
        } else if (out.error === "CONFIRMATION_REQUIRED") {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Waiting for your confirmation to cancel",
            detail: "Your appointment remains active until confirmed.",
            badgeText: "Pending",
            badgeTone: "amber",
            timeLabel,
            kind: "pending",
            isLive: true,
          });
        } else {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Cancellation not completed",
            detail: String(out.message ?? "Your appointment was not modified."),
            badgeText: "Blocked",
            badgeTone: "red",
            timeLabel,
            kind: "alert",
          });
        }
        continue;
      }

      if (tool === "get_operation_status") {
        if (out.db_verified === true) {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: `Action Completed: Verified saved ${String(out.operation ?? "booking")}${bookingId ? ` (${bookingId})` : ""}`,
            detail: "Confirmed present in clinic records without duplicate changes.",
            badgeText: "Completed",
            badgeTone: "green",
            timeLabel,
            kind: "completed",
          });
        } else {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Checked status: Previous change did not go through",
            detail: "No appointment was altered.",
            badgeText: "Not Saved",
            badgeTone: "amber",
            timeLabel,
            kind: "alert",
          });
        }
        continue;
      }

      if (tool === "create_handoff_ticket") {
        const isCallback = String(out.status ?? "") === "CALLBACK_TICKET";
        rows.push({
          key: `act-${ev.id}-${ev.turn_id}`,
          title: isCallback ? "Callback request saved for clinic desk" : "Human desk handoff requested",
          detail: String(out.message ?? "A clinic coordinator will follow up with context."),
          badgeText: isCallback ? "Callback" : "Pending",
          badgeTone: "amber",
          timeLabel,
          kind: "pending",
          isLive: !isCallback,
        });
      }
      continue;
    }

    if (
      (ev.event_type === "db_verified" || ev.event_type === "reconciled") &&
      p.db_verified === true &&
      !coveredDbTurns.has(`${ev.turn_id}-book_appointment`) &&
      !coveredDbTurns.has(`${ev.turn_id}-reschedule_appointment`) &&
      !coveredDbTurns.has(`${ev.turn_id}-cancel_appointment`) &&
      !coveredDbTurns.has(`${ev.turn_id}-get_operation_status`)
    ) {
      const op = String(p.operation ?? "update");
      const bookingId = p.booking_id ? String(p.booking_id) : "";
      rows.push({
        key: `db-${ev.id}-${ev.turn_id}`,
        title: `Action Completed: ${op} verified${bookingId ? ` (${bookingId})` : ""}`,
        detail: String(p.doctor_name ?? "Confirmed in clinic records."),
        badgeText: "Completed",
        badgeTone: "green",
        timeLabel,
        kind: "completed",
      });
    } else if (ev.event_type === "verification_gate" && p.allowed === false) {
      rows.push({
        key: `gate-${ev.id}-${ev.turn_id}`,
        title: "Safety check paused unconfirmed response",
        detail: "Waiting for verified clinic record confirmation.",
        badgeText: "Safety",
        badgeTone: "amber",
        timeLabel,
        kind: "alert",
      });
    } else if (ev.event_type === "llm_timeout" || ev.event_type === "escalation_needed") {
      rows.push({
        key: `rec-${ev.id}-${ev.turn_id}`,
        title: ev.event_type === "escalation_needed" ? "Recovered from delayed response" : "Checking clinic response delay…",
        detail: "Keeping your records safe while reconnecting cleanly.",
        badgeText: "Recovering",
        badgeTone: "amber",
        timeLabel,
        kind: "alert",
        isLive: ev.event_type === "llm_timeout",
      });
    }
  }

  return rows.reverse();
}

function getRescheduledAndTouchedIds(events: CallEventItem[]): {
  rescheduledIds: Set<string>;
  touchedIds: Set<string>;
} {
  const rescheduledIds = new Set<string>();
  const touchedIds = new Set<string>();

  for (const ev of events) {
    let payload: Record<string, unknown> | null = null;
    if (ev.event_type === "tool_result") {
      payload = (ev.payload?.output ?? null) as Record<string, unknown> | null;
    } else if (ev.event_type === "db_verified" || ev.event_type === "reconciled") {
      payload = ev.payload ?? null;
    }
    if (!payload || payload.db_verified !== true) continue;
    const bid = typeof payload.booking_id === "string" ? payload.booking_id : "";
    if (!bid) continue;
    touchedIds.add(bid);
    if (payload.operation === "reschedule") {
      rescheduledIds.add(bid);
    }
  }
  return { rescheduledIds, touchedIds };
}

export function Ledger({
  connected,
  agentVoiceState,
  verifiedPatientId,
  verifiedPatientName,
  pendingHandoffCount,
  events,
  appointments,
}: LedgerProps) {
  const seenReceiptsRef = useRef<Set<string>>(new Set());
  const pulseTimersRef = useRef<Map<string, number>>(new Map());
  const [pulseMap, setPulseMap] = useState<Map<string, "emerald" | "amber">>(() => new Map());

  useEffect(() => {
    const timers = pulseTimersRef.current;
    return () => {
      timers.forEach((t) => window.clearTimeout(t));
      timers.clear();
    };
  }, []);

  // Trigger a clean 2-second emerald (book/reschedule) or amber (cancel) pulse on newly verified mutations.
  useEffect(() => {
    for (const ev of events) {
      let payload: Record<string, unknown> | null = null;
      if (ev.event_type === "tool_result") {
        payload = (ev.payload?.output ?? null) as Record<string, unknown> | null;
      } else if (ev.event_type === "db_verified" || ev.event_type === "reconciled") {
        payload = ev.payload ?? null;
      }
      if (!payload || payload.db_verified !== true) continue;
      const bid = typeof payload.booking_id === "string" ? payload.booking_id : "";
      if (!bid) continue;

      const receiptKey = `${ev.turn_id}-${String(payload.operation ?? "")}-${bid}`;
      if (seenReceiptsRef.current.has(receiptKey)) continue;
      seenReceiptsRef.current.add(receiptKey);

      const tone: "emerald" | "amber" = payload.operation === "cancel" ? "amber" : "emerald";
      setPulseMap((prev) => {
        const next = new Map(prev);
        next.set(bid, tone);
        return next;
      });
      const prevTimer = pulseTimersRef.current.get(bid);
      if (prevTimer !== undefined) {
        window.clearTimeout(prevTimer);
      }
      const timer = window.setTimeout(() => {
        pulseTimersRef.current.delete(bid);
        setPulseMap((prev) => {
          if (!prev.has(bid)) return prev;
          const next = new Map(prev);
          next.delete(bid);
          return next;
        });
      }, 2000);
      pulseTimersRef.current.set(bid, timer);
    }
  }, [events]);

  const currentStatus = deriveCurrentStatus(connected, agentVoiceState, events, pendingHandoffCount);
  const actionRows = buildActionResults(events);
  const { rescheduledIds, touchedIds } = getRescheduledAndTouchedIds(events);

  const visibleAppointments = verifiedPatientId
    ? appointments.filter((a) => a.patient_id === verifiedPatientId)
    : appointments;

  const sortedAppointments = [...visibleAppointments].sort((a, b) => {
    const aTouched = touchedIds.has(a.id) ? 0 : 1;
    const bTouched = touchedIds.has(b.id) ? 0 : 1;
    if (aTouched !== bTouched) return aTouched - bTouched;
    const aCancelled = a.status === "CANCELLED" ? 1 : 0;
    const bCancelled = b.status === "CANCELLED" ? 1 : 0;
    return aCancelled - bCancelled;
  });

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16, minWidth: 0 }}>
      {/* Top Card — Status & Actions/Results */}
      <section className="card" aria-labelledby="status-heading">
        <div className="card-header">
          <h2 id="status-heading" className="card-title">
            <Activity size={16} color="#2dd4bf" aria-hidden="true" /> Status
          </h2>
          <span className={`pill ${currentStatus.toneClass}`} aria-live="polite">
            {currentStatus.isLivePulse ? (
              <span
                className={`vd-pulse-dot ${currentStatus.toneClass === "amber" ? "amber" : currentStatus.toneClass === "blue" ? "blue" : "green"}`}
                aria-hidden="true"
              />
            ) : (
              <Loader
                size="sm"
                shape={currentStatus.orbShape}
                color={currentStatus.orbColor}
                speed={currentStatus.speed}
                width={14}
                height={14}
              />
            )}
            {currentStatus.badgeText}
          </span>
        </div>

        <div className="status-banner" aria-live="polite">
          <div>
            <div style={{ fontSize: 14, fontWeight: 700, color: "var(--text)" }}>
              {currentStatus.title}
            </div>
            <div style={{ fontSize: 12.5, color: "var(--muted)", marginTop: 2 }}>
              {currentStatus.subtitle}
            </div>
          </div>
        </div>

        <div style={{ fontSize: 12, fontWeight: 600, color: "var(--subtle)", textTransform: "uppercase", letterSpacing: "0.04em" }}>
          Actions & Results
        </div>

        <div className="scroll-box" style={{ maxHeight: 220 }} role="log" aria-live="polite" aria-label="Actions and results feed">
          {actionRows.length === 0 ? (
            <div className="event-item" style={{ color: "var(--subtle)" }}>
              Completed actions, slot searches, and confirmations will appear here in real time.
            </div>
          ) : (
            actionRows.map((row) => (
              <div
                key={row.key}
                className="event-item action-row-enter"
                style={{
                  borderColor:
                    row.kind === "completed"
                      ? "rgba(74, 222, 128, 0.45)"
                      : row.kind === "pending"
                        ? "rgba(56, 189, 248, 0.35)"
                        : row.kind === "alert"
                          ? "rgba(251, 191, 36, 0.42)"
                          : "var(--border)",
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 8 }}>
                  <strong style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13 }}>
                    {row.kind === "completed" ? (
                      <CheckCircle2 size={14} color="#4ade80" aria-hidden="true" />
                    ) : row.kind === "pending" ? (
                      <Clock size={14} color="#38bdf8" aria-hidden="true" />
                    ) : row.kind === "alert" ? (
                      <ShieldAlert size={14} color="#fbbf24" aria-hidden="true" />
                    ) : (
                      <AlertCircle size={14} color="#94a3b8" aria-hidden="true" />
                    )}
                    {row.title}
                  </strong>
                  <span className={`pill ${row.badgeTone}`} style={{ flexShrink: 0 }}>
                    {row.isLive && (
                      <span
                        className={`vd-pulse-dot ${row.badgeTone === "amber" ? "amber" : "blue"}`}
                        aria-hidden="true"
                      />
                    )}
                    {row.badgeText}
                  </span>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", gap: 8, marginTop: 4, fontSize: 12, color: "var(--muted)" }}>
                  <span>{row.detail}</span>
                  {row.timeLabel && <span style={{ color: "var(--subtle)", flexShrink: 0 }}>{row.timeLabel}</span>}
                </div>
              </div>
            ))
          )}
        </div>
      </section>

      {/* Bottom Card — Your Appointments */}
      <section className="card" aria-labelledby="appointments-heading">
        <div className="card-header">
          <h2 id="appointments-heading" className="card-title">
            <Calendar size={16} color="#2dd4bf" aria-hidden="true" /> Your Appointments
          </h2>
          {verifiedPatientId ? (
            <span className="pill green">{verifiedPatientName ?? verifiedPatientId}</span>
          ) : (
            <span className="pill">Clinic Schedule</span>
          )}
        </div>

        {!verifiedPatientId && (
          <div style={{ fontSize: 12.5, color: "var(--subtle)" }}>
            Verify your registered phone number and 4-digit PIN on the call to view only your personal appointments.
          </div>
        )}

        <div className="scroll-box" style={{ maxHeight: 240 }} aria-label="Your appointments list">
          {sortedAppointments.length === 0 ? (
            <div className="event-item" style={{ color: "var(--subtle)" }}>
              No appointments found under your profile yet. Ask VeriDesk to book one for you.
            </div>
          ) : (
            sortedAppointments.map((apt) => {
              const isCancelled = apt.status === "CANCELLED";
              const isRescheduled = apt.status === "RESCHEDULED" || (!isCancelled && rescheduledIds.has(apt.id));
              const badgeLabel = isCancelled ? "Cancelled" : isRescheduled ? "Rescheduled" : "Confirmed";
              const badgeClass = isCancelled ? "red" : isRescheduled ? "blue" : "green";
              const wasUpdatedNow = touchedIds.has(apt.id);
              const activePulse = pulseMap.get(apt.id);

              return (
                <div
                  key={apt.id}
                  className={`event-item ${activePulse === "emerald" ? "apt-pulse-emerald" : activePulse === "amber" ? "apt-pulse-amber" : ""}`}
                  style={{
                    borderColor: wasUpdatedNow ? "rgba(45, 212, 191, 0.55)" : "var(--border)",
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                    <strong style={{ fontSize: 13.5, color: "var(--text)" }}>
                      {apt.doctor_name}
                    </strong>
                    <span className={`pill ${badgeClass}`}>{badgeLabel}</span>
                  </div>

                  <div style={{ fontSize: 12.5, color: "var(--muted)", marginTop: 4 }}>
                    {apt.date_label} · {apt.time_label}
                    {apt.service_type ? ` · ${apt.service_type}` : ""}
                  </div>

                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 6, fontSize: 12, color: "var(--subtle)" }}>
                    <span>
                      Ref: <code>{apt.id}</code>
                      {!verifiedPatientId && apt.patient_name ? ` · ${apt.patient_name}` : ""}
                    </span>
                    {wasUpdatedNow && <span style={{ color: "#5eead4", fontWeight: 600 }}>Updated live</span>}
                  </div>
                </div>
              );
            })
          )}
        </div>
      </section>
    </div>
  );
}
