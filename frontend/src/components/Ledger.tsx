import { useEffect, useRef, useState } from "react";
import { Activity, AlertCircle, Calendar, CalendarPlus, Check, CheckCircle2, Clock, Copy, ShieldAlert, Stethoscope } from "lucide-react";
import type { AppointmentItem, CallEventItem, DoctorProfileItem } from "../App.tsx";
import { cn } from "../lib/utils.ts";

export type MobileCallPane = "conversation" | "proof" | "appointments";

const SHORT_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

function formatIsoDateHuman(iso?: string | null, fallbackSlotId?: string): string | null {
  if (iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso.trim());
    if (m) {
      const month = SHORT_MONTHS[Number(m[2]) - 1];
      const day = Number(m[3]);
      if (month && day >= 1 && day <= 31) {
        return `${day} ${month} ${m[1]}`;
      }
    }
  }
  if (fallbackSlotId) {
    const sm = /(\d{4})(\d{2})(\d{2})-\d{4}$/.exec(fallbackSlotId.trim());
    if (sm) {
      const month = SHORT_MONTHS[Number(sm[2]) - 1];
      const day = Number(sm[3]);
      if (month && day >= 1 && day <= 31) {
        return `${day} ${month} ${sm[1]}`;
      }
    }
  }
  return null;
}

function formatAppointmentDateTime(apt: AppointmentItem): string {
  const fullDate = formatIsoDateHuman(apt.start_iso, apt.slot_id) || apt.date_label;
  return apt.time_label ? `${fullDate} · ${apt.time_label}` : fullDate;
}

function formatBookedDateTime(iso?: string | null): string | null {
  const datePart = formatIsoDateHuman(iso);
  if (!datePart || !iso) return datePart;
  const tm = /T(\d{2}):(\d{2})/.exec(iso);
  if (!tm) return datePart;
  const h24 = Number(tm[1]);
  const ampm = h24 >= 12 ? "PM" : "AM";
  const h12 = h24 % 12 === 0 ? 12 : h24 % 12;
  return `${datePart}, ${h12}:${tm[2]} ${ampm}`;
}

function parseAppointmentIsoRange(apt: AppointmentItem): { startStamp: string; endStamp: string } {
  const now = new Date();
  let y = now.getFullYear();
  let m = now.getMonth() + 1;
  let d = now.getDate();
  let hh = 10;
  let mm = 0;

  const isoMatch = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(apt.start_iso || "");
  const slotMatch = /(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})$/.exec(apt.slot_id || "");
  if (isoMatch) {
    y = Number(isoMatch[1]);
    m = Number(isoMatch[2]);
    d = Number(isoMatch[3]);
    hh = Number(isoMatch[4]);
    mm = Number(isoMatch[5]);
  } else if (slotMatch) {
    y = Number(slotMatch[1]);
    m = Number(slotMatch[2]);
    d = Number(slotMatch[3]);
    hh = Number(slotMatch[4]);
    mm = Number(slotMatch[5]);
  } else {
    const tMatch = /(\d{1,2}):(\d{2})\s*(AM|PM)/i.exec(apt.time_label || "");
    if (tMatch) {
      hh = Number(tMatch[1]) % 12;
      if (tMatch[3].toUpperCase() === "PM") hh += 12;
      mm = Number(tMatch[2]);
    }
    const parsed = Date.parse(`${apt.date_label} ${y}`);
    if (!Number.isNaN(parsed)) {
      const dt = new Date(parsed);
      m = dt.getMonth() + 1;
      d = dt.getDate();
    }
  }

  const endTotalMin = hh * 60 + mm + 30;
  const endHh = Math.floor(endTotalMin / 60) % 24;
  const endMm = endTotalMin % 60;
  return {
    startStamp: `${y}${pad2(m)}${pad2(d)}T${pad2(hh)}${pad2(mm)}00`,
    endStamp: `${y}${pad2(m)}${pad2(d)}T${pad2(endHh)}${pad2(endMm)}00`,
  };
}

function escapeIcs(val: string): string {
  return val.replace(/\\/g, "\\\\").replace(/;/g, "\\;").replace(/,/g, "\\,").replace(/\r?\n/g, "\\n");
}

function downloadAppointmentIcs(apt: AppointmentItem): void {
  const { startStamp, endStamp } = parseAppointmentIsoRange(apt);
  const utcNow = new Date().toISOString().replace(/[-:]/g, "").slice(0, 15) + "Z";
  const summary = `Appointment — ${apt.doctor_name}`;
  const description = `Booking Reference: ${apt.id}\nDoctor: ${apt.doctor_name}\nService: ${apt.service_type || "Consultation"}\nClinic: Apex Care Clinic, Vasai`;

  const lines = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//VeriDesk//Apex Care Clinic//EN",
    "CALSCALE:GREGORIAN",
    "BEGIN:VEVENT",
    `UID:${apt.id}@veridesk.local`,
    `DTSTAMP:${utcNow}`,
    `DTSTART;TZID=Asia/Kolkata:${startStamp}`,
    `DTEND;TZID=Asia/Kolkata:${endStamp}`,
    `SUMMARY:${escapeIcs(summary)}`,
    `LOCATION:${escapeIcs("Apex Care Clinic, Vasai")}`,
    `DESCRIPTION:${escapeIcs(description)}`,
    "END:VEVENT",
    "END:VCALENDAR",
  ].join("\r\n");

  const blob = new Blob([lines], { type: "text/calendar;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${apt.id}-appointment.ics`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function formatAppointmentReceipt(apt: AppointmentItem): string {
  const lines = [
    "Apex Care Clinic, Vasai — Appointment Receipt",
    `Booking ID: ${apt.id}`,
    `Doctor: ${apt.doctor_name}`,
    `Date & Time: ${formatAppointmentDateTime(apt)}`,
    `Service: ${apt.service_type || "Consultation"}`,
  ];
  const booked = formatBookedDateTime(apt.created_at);
  if (booked) {
    lines.push(`Booked On: ${booked}`);
  }
  return lines.join("\n");
}

interface LedgerProps {
  connected: boolean;
  agentVoiceState: string;
  verifiedPatientId: string | null;
  verifiedPatientName?: string | null;
  pendingHandoffCount: number;
  events: CallEventItem[];
  appointments: AppointmentItem[];
  doctors?: DoctorProfileItem[];
  mobileTab?: MobileCallPane;
}

interface ActionRow {
  key: string;
  title: string;
  detail: string;
  statusNote: string;
  timeLabel: string;
  kind: "completed" | "pending" | "alert" | "info";
  isLive?: boolean;
}

export function deriveCurrentStatus(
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

  if (agentVoiceState === "reconnecting") {
    return {
      title: "Reconnecting…",
      subtitle: "Restoring your voice link cleanly without losing your conversation or bookings.",
      badgeText: "Reconnecting",
      toneClass: "amber",
      orbColor: "#f59e0b",
      orbShape: "ripple",
      speed: 1.5,
      isLivePulse: true,
    };
  }

  const maxTurnId = events.reduce((max, ev) => (ev.turn_id > max ? ev.turn_id : max), -1);
  const turnEvents = maxTurnId >= 0 ? events.filter((ev) => ev.turn_id === maxTurnId) : [];

  let verifiedReceipt: CallEventItem | null = null;
  for (let i = turnEvents.length - 1; i >= 0; i--) {
    const ev = turnEvents[i];
    if (ev.event_type === "tool_result") {
      const out = (ev.payload?.output ?? {}) as Record<string, unknown>;
      if (
        out.db_verified === true &&
        (out.operation === "book" || out.operation === "reschedule" || out.operation === "cancel" || out.committed === true)
      ) {
        verifiedReceipt = ev;
        break;
      }
    } else if ((ev.event_type === "db_verified" || ev.event_type === "reconciled") && ev.payload?.db_verified === true) {
      verifiedReceipt = ev;
      break;
    }
  }

  if (verifiedReceipt && agentVoiceState !== "listening") {
    const out = (
      verifiedReceipt.event_type === "tool_result" ? verifiedReceipt.payload?.output : verifiedReceipt.payload
    ) as Record<string, unknown>;
    const bookingRef = out?.booking_id ? ` (${String(out.booking_id)})` : "";
    const op = String(out?.operation ?? "");
    const tool = String(verifiedReceipt.payload?.tool ?? "");
    const isCancel = op === "cancel" || tool === "cancel_appointment";
    const isReschedule = op === "reschedule" || tool === "reschedule_appointment";
    const msg = isCancel
      ? `Cancellation saved in clinic records${bookingRef}.`
      : isReschedule
        ? `Updated appointment confirmed${bookingRef}.`
        : `Appointment confirmed in clinic records${bookingRef}.`;
    return {
      title: isCancel ? "Appointment cancelled" : isReschedule ? "Appointment rescheduled" : "Booking verified",
      subtitle: msg,
      badgeText: isCancel ? "Cancelled" : isReschedule ? "Rescheduled" : "DB Verified",
      toneClass: isCancel ? "amber" : "green",
      orbColor: isCancel ? "#f59e0b" : "#10b981",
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
    const toolName = String(latestStateChange?.payload?.tool ?? latestToolEv?.payload?.tool ?? "");
    if (toolName === "list_available_slots") {
      return {
        title: "Searching available slots…",
        subtitle: "Checking open doctor timings matching your request.",
        badgeText: "Searching",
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
        badgeText: "Lookup",
        toneClass: "blue",
        orbColor: "#38bdf8",
        orbShape: "sphere",
        speed: 1.3,
        isLivePulse: true,
      };
    }
    if (toolName === "book_appointment") {
      return {
        title: "Booking appointment…",
        subtitle: "Reserving slot and verifying database confirmation.",
        badgeText: "Committing",
        toneClass: "blue",
        orbColor: "#38bdf8",
        orbShape: "sphere",
        speed: 1.35,
        isLivePulse: true,
      };
    }
    if (toolName === "reschedule_appointment") {
      return {
        title: "Updating appointment…",
        subtitle: "Swapping to your newly confirmed slot.",
        badgeText: "Updating",
        toneClass: "blue",
        orbColor: "#38bdf8",
        orbShape: "sphere",
        speed: 1.35,
        isLivePulse: true,
      };
    }
    if (toolName === "cancel_appointment") {
      return {
        title: "Cancelling appointment…",
        subtitle: "Updating clinic schedule records safely.",
        badgeText: "Cancelling",
        toneClass: "amber",
        orbColor: "#f59e0b",
        orbShape: "sphere",
        speed: 1.35,
        isLivePulse: true,
      };
    }
    return {
      title: "Understanding your request…",
      subtitle: "Preparing the best verified next step.",
      badgeText: "Thinking",
      toneClass: "blue",
      orbColor: "#38bdf8",
      orbShape: "sphere",
      speed: 1.2,
      isLivePulse: true,
    };
  }

  if (agentVoiceState === "listening") {
    return {
      title: "Listening to you…",
      subtitle: "Speak naturally whenever you are ready.",
      badgeText: "Listening",
      toneClass: "blue",
      orbColor: "#38bdf8",
      orbShape: "sphere",
      speed: 0.9,
      isLivePulse: true,
    };
  }

  if (agentVoiceState === "speaking") {
    return {
      title: "VeriDesk is responding…",
      subtitle: "Speaking verified details from clinic records.",
      badgeText: "Speaking",
      toneClass: "green",
      orbColor: "#10b981",
      orbShape: "sphere",
      speed: 0.9,
      isLivePulse: false,
    };
  }

  return {
    title: "Connecting voice call…",
    subtitle: "Setting up secure clinic audio channel.",
    badgeText: "Connecting",
    toneClass: "blue",
    orbColor: "#38bdf8",
    orbShape: "sphere",
    speed: 1.0,
    isLivePulse: true,
  };
}

export function buildActionResults(events: CallEventItem[]): ActionRow[] {
  const rows: ActionRow[] = [];
  const coveredDbTurns = new Set<string>();

  for (const ev of events) {
    if (ev.event_type === "tool_result") {
      const tool = String(ev.payload?.tool ?? "");
      const out = (ev.payload?.output ?? {}) as Record<string, unknown>;
      if (out.db_verified === true) {
        coveredDbTurns.add(`${ev.turn_id}-${tool}`);
      }
    }
  }

  for (const ev of events) {
    const timeLabel = ev.ts_iso ? ev.ts_iso.slice(11, 19) : "";
    const p = ev.payload ?? {};

    if (ev.event_type === "tool_result") {
      const tool = String(p.tool ?? "");
      const out = (p.output ?? {}) as Record<string, unknown>;

      if (tool === "check_patient_by_phone") {
        const exists = out.exists === true;
        rows.push({
          key: `act-${ev.id}-${ev.turn_id}`,
          title: exists ? "Phone number recognized" : "New caller phone detected",
          detail: exists
            ? "Prompting for 4-digit PIN to verify existing profile."
            : "Guiding new caller to provide full name and secret 4-digit PIN.",
          statusNote: exists ? "Existing" : "New Patient",
          timeLabel,
          kind: "info",
        });
        continue;
      }

      if (tool === "register_patient") {
        if (out.verified === true) {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: `New patient registered (${String(out.patient_name ?? out.patient_id ?? "Patient")})`,
            detail: "Secret 4-digit PIN hashed in SQLite and call session verified.",
            statusNote: "Registered",
            timeLabel,
            kind: "completed",
          });
        } else {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Registration needs details",
            detail: String(out.message ?? "Could not complete new patient setup."),
            statusNote: "Retry",
            timeLabel,
            kind: "alert",
          });
        }
        continue;
      }

      if (tool === "verify_caller") {
        if (out.verified === true) {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: `Caller verified (${String(out.patient_name ?? out.patient_id ?? "Patient")})`,
            detail: "Identity confirmed for clinic schedule changes.",
            statusNote: "Verified",
            timeLabel,
            kind: "completed",
          });
        } else {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Verification failed",
            detail: String(out.message ?? "Phone number or 4-digit PIN did not match."),
            statusNote: "Retry",
            timeLabel,
            kind: "alert",
          });
        }
        continue;
      }

      if (tool === "search_business_facts") {
        const matched = out.matched === true;
        rows.push({
          key: `act-${ev.id}-${ev.turn_id}`,
          title: matched ? "Checked verified clinic FAQ" : "Outside verified FAQ",
          detail: matched
            ? "Retrieved timings, fees, or policy from clinic knowledge base."
            : "Abstained from guessing; ready to offer desk callback.",
          statusNote: matched ? "Grounded" : "Abstained",
          timeLabel,
          kind: matched ? "info" : "alert",
        });
        continue;
      }

      if (tool === "list_available_slots") {
        const count = typeof out.count === "number" ? out.count : Array.isArray(out.slots) ? out.slots.length : 0;
        rows.push({
          key: `act-${ev.id}-${ev.turn_id}`,
          title: count > 0 ? `Found ${count} open slot${count === 1 ? "" : "s"}` : "No open slots matched",
          detail: count > 0 ? "Prepared nearest matching doctor timings." : "Offered nearest alternative doctors or timings.",
          statusNote: count > 0 ? `${count} open` : "None",
          timeLabel,
          kind: count > 0 ? "info" : "pending",
        });
        continue;
      }

      if (tool === "book_appointment" || tool === "reschedule_appointment" || tool === "cancel_appointment") {
        const actionTitle =
          tool === "cancel_appointment"
            ? "Appointment Cancelled"
            : tool === "reschedule_appointment"
              ? "Appointment Rescheduled"
              : "Booking Verified";
        const actionStatusNote =
          tool === "cancel_appointment" ? "Cancelled" : tool === "reschedule_appointment" ? "Rescheduled" : "Verified";
        const bookingId = out.booking_id ? String(out.booking_id) : "";

        if (out.db_verified === true) {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: `${actionTitle}${bookingId ? ` (${bookingId})` : ""}`,
            detail:
              out.doctor_name && out.date_label && out.time_label
                ? `${String(out.doctor_name)} — ${String(out.date_label)} at ${String(out.time_label)}`
                : String(out.message ?? "Saved in clinic records."),
            statusNote: actionStatusNote,
            timeLabel,
            kind: tool === "cancel_appointment" ? "alert" : "completed",
          });
        } else if (out.error === "SLOT_TAKEN") {
          const alts = Array.isArray(out.alternatives) ? out.alternatives.length : 0;
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Slot taken just before commit",
            detail:
              alts > 0
                ? `Found ${alts} nearest open alternative${alts === 1 ? "" : "s"} automatically.`
                : "Searching for nearest open alternatives.",
            statusNote: "Recovered",
            timeLabel,
            kind: "alert",
            isLive: true,
          });
        } else if (out.error === "TIMEOUT_UNKNOWN") {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Delayed save response",
            detail: "Reconciling live SQLite status before confirming.",
            statusNote: "Verifying",
            timeLabel,
            kind: "alert",
            isLive: true,
          });
        } else {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: `Action blocked (${String(out.error ?? "Info needed")})`,
            detail: String(out.message ?? "Verification or confirmation needed first."),
            statusNote: "Notice",
            timeLabel,
            kind: "alert",
          });
        }
        continue;
      }

      if (tool === "get_operation_status") {
        const bookingId = out.booking_id ? String(out.booking_id) : "";
        if (out.db_verified === true && out.committed === true) {
          const opRaw = String(out.operation ?? "book");
          const reconTitle =
            opRaw === "cancel"
              ? "Appointment Cancelled"
              : opRaw === "reschedule"
                ? "Appointment Rescheduled"
                : "Booking Verified";
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: `${reconTitle}${bookingId ? ` (${bookingId})` : ""}`,
            detail: "Reconciled cleanly with SQLite database (zero duplicates).",
            statusNote: "Verified",
            timeLabel,
            kind: "completed",
          });
        } else {
          rows.push({
            key: `act-${ev.id}-${ev.turn_id}`,
            title: "Reconciled: No write committed",
            detail: "Safe to retry without risking duplicate appointments.",
            statusNote: "Clean",
            timeLabel,
            kind: "alert",
          });
        }
        continue;
      }

      if (tool === "create_handoff_ticket") {
        const isWaitlist = out.waitlist_logged === true;
        const isCallback = String(out.status ?? "") === "CALLBACK_TICKET";
        rows.push({
          key: `act-${ev.id}-${ev.turn_id}`,
          title: isWaitlist
            ? `Callback Ticket Logged (${String(out.ticket_id ?? "Waitlist")})`
            : isCallback
              ? `Callback Ticket Logged${out.ticket_id ? ` (${String(out.ticket_id)})` : ""}`
              : `Callback Ticket Logged${out.ticket_id ? ` (${String(out.ticket_id)})` : ""}`,
          detail: String(out.message ?? "A clinic coordinator will follow up with call summary."),
          statusNote: isWaitlist ? "Waitlist" : isCallback ? "Callback" : "Pending",
          timeLabel,
          kind: isWaitlist ? "completed" : "pending",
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
      const op = String(p.operation ?? "book");
      const bookingId = p.booking_id ? String(p.booking_id) : "";
      const evTitle =
        op === "cancel"
          ? "Appointment Cancelled"
          : op === "reschedule"
            ? "Appointment Rescheduled"
            : "Booking Verified";
      rows.push({
        key: `db-${ev.id}-${ev.turn_id}`,
        title: `${evTitle}${bookingId ? ` (${bookingId})` : ""}`,
        detail: String(p.doctor_name ?? "Confirmed in clinic records."),
        statusNote: op === "cancel" ? "Cancelled" : op === "reschedule" ? "Rescheduled" : "Verified",
        timeLabel,
        kind: op === "cancel" ? "alert" : "completed",
      });
    } else if (ev.event_type === "verification_gate" && p.allowed === false) {
      rows.push({
        key: `gate-${ev.id}-${ev.turn_id}`,
        title: "Verification gate held unconfirmed reply",
        detail: "Waiting for SQLite receipt before speaking confirmation.",
        statusNote: "Guarded",
        timeLabel,
        kind: "alert",
      });
    } else if (ev.event_type === "llm_timeout" || ev.event_type === "escalation_needed") {
      rows.push({
        key: `rec-${ev.id}-${ev.turn_id}`,
        title: ev.event_type === "escalation_needed" ? "Recovered from response delay" : "Handling response delay…",
        detail: "Preserving records safely while reconnecting.",
        statusNote: "Recovering",
        timeLabel,
        kind: "alert",
        isLive: ev.event_type === "llm_timeout",
      });
    } else if (ev.event_type === "provider_fallback") {
      const tier = String(p.tier ?? "provider").toUpperCase();
      const target = String(p.to ?? "fallback");
      rows.push({
        key: `fb-${ev.id}-${ev.turn_id}`,
        title: `${tier} switched cleanly to ${target}`,
        detail: String(p.reason ?? "Automatic circuit-breaker failover kept the call uninterrupted."),
        statusNote: "Failover",
        timeLabel,
        kind: "info",
      });
    } else if (ev.event_type === "llm_safe_mode") {
      rows.push({
        key: `safe-${ev.id}-${ev.turn_id}`,
        title: "Safe-Mode priority callback logged",
        detail: "All LLM providers busy — deterministic fallback inserted a desk callback ticket.",
        statusNote: "Safe-Mode",
        timeLabel,
        kind: "alert",
      });
    } else if (ev.event_type === "doctor_selected") {
      rows.push({
        key: `docsel-${ev.id}-${ev.turn_id}`,
        title: `Selected ${String(p.doctor_name ?? p.doctor_id ?? "Doctor")}`,
        detail: "Caller preference passed to voice concierge via interactive card.",
        statusNote: "Selected",
        timeLabel,
        kind: "completed",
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
  doctors = [],
  mobileTab = "conversation",
}: LedgerProps) {
  const seenReceiptsRef = useRef<Set<string>>(new Set());
  const pulseTimersRef = useRef<Map<string, number>>(new Map());
  const copyTimerRef = useRef<number | undefined>(undefined);
  const [pulseMap, setPulseMap] = useState<Map<string, "emerald" | "amber">>(() => new Map());
  const [copiedReceiptId, setCopiedReceiptId] = useState<string | null>(null);

  useEffect(() => {
    const timers = pulseTimersRef.current;
    return () => {
      timers.forEach((t) => window.clearTimeout(t));
      timers.clear();
      if (copyTimerRef.current !== undefined) window.clearTimeout(copyTimerRef.current);
    };
  }, []);

  const handleCopyReceipt = async (apt: AppointmentItem) => {
    try {
      await navigator.clipboard?.writeText(formatAppointmentReceipt(apt));
      setCopiedReceiptId(apt.id);
      if (copyTimerRef.current !== undefined) window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = window.setTimeout(() => {
        setCopiedReceiptId((prev) => (prev === apt.id ? null : prev));
      }, 2000);
    } catch {
      // Clipboard unavailable in insecure fallback
    }
  };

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
    const aCancelled = a.status === "CANCELLED" ? 1 : 0;
    const bCancelled = b.status === "CANCELLED" ? 1 : 0;
    if (aCancelled !== bCancelled) return aCancelled - bCancelled;
    const aTouched = touchedIds.has(a.id) ? 0 : 1;
    const bTouched = touchedIds.has(b.id) ? 0 : 1;
    if (aTouched !== bTouched) return aTouched - bTouched;
    const aKey = a.start_iso ?? a.slot_id;
    const bKey = b.start_iso ?? b.slot_id;
    return aKey.localeCompare(bKey);
  });

  return (
    <div className="ledger-column">
      {/* Top Card — Proof-Before-Promise Timeline */}
      <section
        className={cn(
          "surface-module ledger-card-module",
          mobileTab !== "proof" && "mobile-hidden-pane",
        )}
        aria-labelledby="status-heading"
      >
        <div className="zone-header">
          <h2 id="status-heading" className="zone-title">
            <Activity size={15} color="#2dd4bf" aria-hidden="true" /> Proof &amp; Action Trail
          </h2>
          <span
            className="mono"
            style={{
              fontSize: 11.5,
              color:
                currentStatus.toneClass === "green"
                  ? "#6ee7b7"
                  : currentStatus.toneClass === "amber"
                    ? "#fde68a"
                    : currentStatus.toneClass === "blue"
                      ? "#7dd3fc"
                      : "var(--ink-muted)",
            }}
            aria-live="polite"
          >
            {currentStatus.badgeText}
          </span>
        </div>

        {(() => {
          const idMatch = /\((APT-[A-Z0-9]+)\)/i.exec(currentStatus.subtitle);
          const cleanSub = currentStatus.subtitle.replace(/\s*\((APT-[A-Z0-9]+)\)\.?/i, "").trim();
          const compactDetail = idMatch ? `${idMatch[1]}${cleanSub ? ` · ${cleanSub}` : ""}` : currentStatus.subtitle;
          return (
            <div
              className={`status-hero-row ${currentStatus.toneClass}`}
              aria-live="polite"
              title={`${currentStatus.title} · ${currentStatus.subtitle}`}
              style={{
                margin: "6px 14px 4px",
                padding: "8px 12px",
                borderRadius: 9,
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 8,
                minWidth: 0,
              }}
            >
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 6,
                  minWidth: 0,
                  flex: "1 1 0",
                  overflow: "hidden",
                }}
              >
                <span
                  style={{
                    fontSize: 12,
                    fontWeight: 600,
                    lineHeight: 1.35,
                    color: "var(--ink-primary)",
                    letterSpacing: "-0.01em",
                    whiteSpace: "nowrap",
                    flexShrink: 0,
                  }}
                >
                  {currentStatus.title}
                </span>
                <span aria-hidden="true" style={{ fontSize: 12, color: "var(--ink-muted)", flexShrink: 0 }}>
                  ·
                </span>
                <span
                  style={{
                    fontSize: 12,
                    lineHeight: 1.35,
                    color: "var(--ink-secondary)",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                    minWidth: 0,
                  }}
                >
                  {compactDetail}
                </span>
              </div>

              <span
                className={
                  currentStatus.isLivePulse
                    ? `vd-pulse-dot ${
                        currentStatus.toneClass === "amber" ? "amber" : currentStatus.toneClass === "blue" ? "blue" : "green"
                      }`
                    : undefined
                }
                style={{
                  width: 10,
                  height: 10,
                  borderRadius: 9999,
                  flexShrink: 0,
                  display: "inline-block",
                  background: currentStatus.isLivePulse ? undefined : currentStatus.orbColor,
                  boxShadow: currentStatus.toneClass ? `0 0 8px ${currentStatus.orbColor}88` : undefined,
                }}
                aria-hidden="true"
              />
            </div>
          );
        })()}

        <div className="timeline-scroll" role="log" aria-live="polite" aria-label="Actions and results feed">
          {actionRows.length === 0 ? (
            <div
              style={{
                padding: "12px 14px",
                borderRadius: 9,
                border: "1px dashed var(--line-hairline)",
                color: "var(--ink-muted)",
                fontSize: 12.5,
                lineHeight: 1.5,
              }}
            >
              Every lookup, caller check, and database receipt will log here in real time.
            </div>
          ) : (
            <div className="timeline-rail">
              {actionRows.map((row) => (
                <div key={row.key} className="timeline-entry">
                  <span className={`timeline-node ${row.kind}`} aria-hidden="true">
                    {row.kind === "completed" ? (
                      <CheckCircle2 size={9} color="#34d399" />
                    ) : row.kind === "pending" ? (
                      <Clock size={9} color="#38bdf8" />
                    ) : row.kind === "alert" ? (
                      <ShieldAlert size={9} color="#fbbf24" />
                    ) : (
                      <AlertCircle size={9} color="#94a3b8" />
                    )}
                  </span>

                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: 8 }}>
                    <span style={{ fontSize: 13, fontWeight: 600, color: "var(--ink-primary)" }}>{row.title}</span>
                    <span
                      className="mono"
                      style={{
                        fontSize: 11,
                        color:
                          row.kind === "completed"
                            ? "#6ee7b7"
                            : row.kind === "alert"
                              ? "#fde68a"
                              : row.kind === "pending"
                                ? "#7dd3fc"
                                : "var(--ink-muted)",
                        flexShrink: 0,
                      }}
                    >
                      {row.statusNote}
                    </span>
                  </div>

                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: 8 }}>
                    <span style={{ fontSize: 12, color: "var(--ink-secondary)", lineHeight: 1.4 }}>{row.detail}</span>
                    {row.timeLabel && (
                      <span className="mono" style={{ fontSize: 11, color: "var(--ink-muted)", flexShrink: 0 }}>
                        {row.timeLabel}
                      </span>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </section>

      {/* Bottom Card — Your Appointments Schedule Ledger */}
      <section
        className={cn(
          "surface-module ledger-card-module",
          mobileTab !== "appointments" && "mobile-hidden-pane",
        )}
        aria-labelledby="appointments-heading"
      >
        <div className="zone-header">
          <h2 id="appointments-heading" className="zone-title">
            <Calendar size={15} color="#2dd4bf" aria-hidden="true" /> Your Appointments
          </h2>
          <span className="mono" style={{ fontSize: 11.5, color: verifiedPatientId ? "#6ee7b7" : "var(--ink-muted)" }}>
            {verifiedPatientId
              ? verifiedPatientName ?? verifiedPatientId
              : sortedAppointments.length > 0
                ? `${sortedAppointments.length} total`
                : "Unverified"}
          </span>
        </div>

        {!verifiedPatientId && (
          <div style={{ padding: "0 20px 8px", fontSize: 12, color: "var(--ink-muted)", lineHeight: 1.45 }}>
            Verify phone &amp; 4-digit PIN during a call to load your personal appointments.
          </div>
        )}

        <div className="appointments-scroll" aria-label="Your appointments list">
          {sortedAppointments.length === 0 ? (
            <div
              style={{
                padding: "12px 14px",
                borderRadius: 9,
                border: "1px dashed var(--line-hairline)",
                color: "var(--ink-muted)",
                fontSize: 12.5,
              }}
            >
              No appointments found under this profile yet.
            </div>
          ) : (
            sortedAppointments.map((apt) => {
              const isCancelled = apt.status === "CANCELLED";
              const isRescheduled = apt.status === "RESCHEDULED" || (!isCancelled && rescheduledIds.has(apt.id));
              const passState = isCancelled ? "cancelled" : isRescheduled ? "rescheduled" : "confirmed";
              const statusLabel = isCancelled ? "CANCELLED" : isRescheduled ? "Rescheduled" : "Confirmed";
              const statusColor = isCancelled ? "#fca5a5" : isRescheduled ? "#38bdf8" : "#34d399";
              const wasUpdatedNow = touchedIds.has(apt.id);
              const activePulse = pulseMap.get(apt.id);
              const scheduleLabel = formatAppointmentDateTime(apt);
              const bookedLabel = formatBookedDateTime(apt.created_at);

              return (
                <div
                  key={apt.id}
                  data-apt-id={apt.id}
                  data-apt-status={apt.status}
                  className={`apt-pass ${passState} ${
                    activePulse === "emerald" ? "apt-pulse-emerald" : activePulse === "amber" ? "apt-pulse-amber" : ""
                  }`}
                  style={{
                    borderColor: isCancelled
                      ? "rgba(248, 113, 113, 0.35)"
                      : wasUpdatedNow
                        ? "rgba(45, 212, 191, 0.45)"
                        : undefined,
                    opacity: isCancelled ? 0.72 : undefined,
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                    <strong
                      style={{
                        fontSize: 13.5,
                        color: isCancelled ? "var(--ink-secondary)" : "var(--ink-primary)",
                        letterSpacing: "-0.01em",
                        textDecoration: isCancelled ? "line-through" : undefined,
                      }}
                    >
                      {apt.doctor_name}
                    </strong>
                    <span
                      className="apt-status-inline"
                      style={{
                        color: statusColor,
                        ...(isCancelled
                          ? {
                              padding: "2px 8px",
                              borderRadius: 999,
                              background: "rgba(239, 68, 68, 0.14)",
                              border: "1px solid rgba(248, 113, 113, 0.42)",
                              fontSize: 10.5,
                              fontWeight: 700,
                              letterSpacing: "0.03em",
                            }
                          : {}),
                      }}
                    >
                      <span className="apt-status-dot" aria-hidden="true" />
                      {statusLabel}
                    </span>
                  </div>

                  <div
                    className="tabular"
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: 6,
                      fontSize: 12.5,
                      fontWeight: 550,
                      color: isCancelled ? "var(--ink-muted)" : "var(--ink-primary)",
                      textDecoration: isCancelled ? "line-through" : undefined,
                      flexWrap: "wrap",
                    }}
                  >
                    <Calendar
                      size={12}
                      aria-hidden="true"
                      style={{ flexShrink: 0, color: isCancelled ? "var(--ink-muted)" : "#2dd4bf" }}
                    />
                    <span>{scheduleLabel}</span>
                    {apt.service_type && (
                      <span style={{ color: "var(--ink-secondary)", fontWeight: 400 }}>· {apt.service_type}</span>
                    )}
                  </div>

                  <div
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      gap: 8,
                      fontSize: 11.5,
                      color: "var(--ink-muted)",
                      flexWrap: "wrap",
                    }}
                  >
                    <span className="mono" title={apt.created_at ?? undefined}>
                      {apt.id}
                      {bookedLabel ? ` · Booked ${bookedLabel}` : ""}
                    </span>
                    {wasUpdatedNow && (
                      <span style={{ color: "#2dd4bf", fontWeight: 600, fontSize: 11.5 }}>Updated live</span>
                    )}
                  </div>

                  {!isCancelled && (
                    <div className="apt-actions-row">
                      <button
                        type="button"
                        className="apt-action-btn"
                        onClick={() => downloadAppointmentIcs(apt)}
                        aria-label={`Add ${apt.doctor_name} appointment ${apt.id} to calendar`}
                      >
                        <CalendarPlus size={12} aria-hidden="true" />
                        <span>Add to Calendar (.ics)</span>
                      </button>

                      <button
                        type="button"
                        className="apt-action-btn"
                        onClick={() => void handleCopyReceipt(apt)}
                        aria-label={`Copy receipt for appointment ${apt.id}`}
                      >
                        {copiedReceiptId === apt.id ? (
                          <>
                            <Check size={12} color="#34d399" aria-hidden="true" />
                            <span style={{ color: "#6ee7b7" }}>Copied!</span>
                          </>
                        ) : (
                          <>
                            <Copy size={12} aria-hidden="true" />
                            <span>Copy Receipt</span>
                          </>
                        )}
                      </button>
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      </section>

      {/* Compact Our Doctors Credentials Module */}
      {doctors.length > 0 && (
        <section
          className={cn(
            "surface-module our-doctors-module",
            mobileTab !== "appointments" && "mobile-hidden-pane",
          )}
          aria-labelledby="our-doctors-heading"
        >
          <div className="zone-header" style={{ padding: "11px 18px 9px" }}>
            <h2 id="our-doctors-heading" className="zone-title" style={{ fontSize: 13.5 }}>
              <Stethoscope size={14} color="#2dd4bf" aria-hidden="true" /> Our Doctors
            </h2>
            <span className="mono" style={{ fontSize: 11, color: "var(--verdigris-400)" }}>
              {doctors.length} Active
            </span>
          </div>

          <div className="our-doctors-list">
            {doctors.slice(0, 3).map((doc) => {
              const isSpecialist =
                (doc.role_type || doc.specialty || "").toLowerCase().includes("specialist");
              const roleBadge = isSpecialist ? "Specialist" : "MD General";
              const validYear = (doc.license_valid_until || "2029-12-31").slice(0, 4);
              const qual = doc.qualification || doc.specialty;

              return (
                <div key={doc.id} className="our-doctor-row">
                  <div className="our-doctor-top">
                    <div className="our-doctor-name-group">
                      <span className="our-doctor-name">{doc.name}</span>
                      <span className={`doc-role-badge ${isSpecialist ? "specialist" : ""}`}>
                        {roleBadge}
                      </span>
                    </div>
                    <div style={{ display: "inline-flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
                      {typeof doc.available_slot_count === "number" && (
                        <span
                          className="mono"
                          data-testid={`our-doctor-slots-${doc.id}`}
                          style={{
                            fontSize: 10.5,
                            fontWeight: 600,
                            padding: "1px 7px",
                            borderRadius: 999,
                            background:
                              doc.available_slot_count > 0 ? "rgba(16, 185, 129, 0.14)" : "rgba(245, 158, 11, 0.14)",
                            border: `1px solid ${
                              doc.available_slot_count > 0 ? "rgba(52, 211, 153, 0.36)" : "rgba(251, 191, 36, 0.38)"
                            }`,
                            color: doc.available_slot_count > 0 ? "#6ee7b7" : "#fde68a",
                          }}
                        >
                          {doc.available_slot_count} open
                        </span>
                      )}
                      <span className="mono" style={{ fontSize: 10.5, color: "var(--ink-muted)" }}>
                        ₹{doc.fee_inr} · {validYear}
                      </span>
                    </div>
                  </div>
                  <div
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      gap: 8,
                      fontSize: 11.5,
                      color: "var(--ink-muted)",
                    }}
                  >
                    <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {qual}
                    </span>
                    {doc.license_number && (
                      <span className="mono" style={{ fontSize: 10.5, flexShrink: 0 }}>
                        {doc.license_number}
                      </span>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}
    </div>
  );
}
