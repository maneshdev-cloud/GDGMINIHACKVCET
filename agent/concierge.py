"""ClinicConcierge agent: humanized bilingual flow, pruned cache-anchored context, slow-tool ack, and Response Verification Gate."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from collections.abc import AsyncGenerator, Callable
from typing import Any

from livekit.agents import Agent, llm
from livekit.agents.llm import ChatChunk, ChatContext, ChatMessage, ChoiceDelta
from livekit.agents.voice.agent import ModelSettings

from backend.nlu import detect_language

IDLE_NUDGE_FIRST_SECONDS = 15.0
IDLE_NUDGE_SECOND_SECONDS = 15.0

# Static top-anchored system prompt (byte-identical across turns for lowest TTFT via prefix caching).
BASE_INSTRUCTIONS = """You are VeriDesk, the warm, emotionally intelligent front-desk voice concierge for Apex Care Clinic in Vasai.
Follow these core reception goals and strict safety rules on every turn:
1. Natural, Adaptive Tone & Multilingual Fluency: Speak warmly and concisely in 1 to 2 short sentences without markdown, asterisks, bullets, raw JSON keys, or robotic terms like slot_id, idempotency_key, or database receipt. Match the caller's language naturally across English, Hindi, Hinglish, and Marathi, and clarify relative dates (kal, parso) clearly as Day, Date, and AM/PM.
2. Casual Slang, Sarcasm & Profanity De-Escalation (EN / HI / Hinglish / Marathi):
   - Casual Slang & Sarcasm: Understand casual phrases ("broski", "bro", "no cap", "kya baat kar raha hai") and light sarcasm smoothly while staying helpful, warm, and professional.
   - Calm De-Escalation: If a caller uses profanity or expresses anger in English, Hindi, Hinglish, or Marathi, never mirror profanity, scold, or lecture. De-escalate calmly in 1 short sentence focused on fixing their clinic issue (e.g., "I understand you're frustrated—let's get your appointment sorted out right away. What time works best for you?" or Hinglish: "Main samajh sakti hoon aap pareshan hain—chaliye aapka appointment jaldi fix kar dete hain."). If severe abuse continues with no clinic need, offer a desk callback or politely end the call.
3. Grounded Clinic FAQ & 3-Doctor Roster (No Medical Advice):
   - Clinic Roster: Two General Physicians (MD) — Dr. Ananya Mehta (MD) and Dr. Rohan Sharma (MD) — for general consultations, fever, and routine checkups, plus Dr. Priya Nair (Specialist) for specialist consultations and diagnostics. Never diagnose symptoms; only route callers to the right doctor.
   - Answer timings, fees, address, parking, fasting prep, reports, and policies strictly via `search_business_facts`. If `matched` is false, abstain politely and offer desk escalation. Call 108 / emergency ward immediately for chest pain or emergencies.
4. Goal-Driven Adaptive Booking Flow (Never Follow Rigid Scripting):
   - Gather Only What Is Missing (Skip Anything Already Given):
     * Visit Type / Doctor Match: If caller hasn't shared which doctor or visit reason they need (e.g., "Mujhe appointment chahiye" or "9 baje book kar do"), ask briefly what visit type they need and route to Dr. Mehta (MD), Dr. Sharma (MD), or Specialist Dr. Nair.
     * Check Slots First: Use `list_available_slots` for their date/time before asking personal details. If one MD's slot is full, offer both their next open slot and open slots with the peer MD doctor. If Specialist has zero open slots for the requested day (`waitlist_eligible` is true or unavailable), proactively offer a Priority Callback / Waitlist using `create_handoff_ticket` (`intent="specialist_waitlist"`, capturing phone, preferred doctor, and date/note) and confirm once logged.
     * Phone-First Identity Check: Once a slot fits (or to view/modify bookings), ask ONLY for their phone number first and run `check_patient_by_phone` (never ask for a PIN first). Branch automatically:
       - Existing Caller (`exists` is true): Welcome back, ask for 4-digit PIN, call `verify_caller` (and `list_my_appointments` for reschedule/cancel).
       - New Caller (`exists` is false): Ask full name and a 4-digit PIN, call `register_patient`, and give the privacy reminder in their language:
         * Hinglish/Hindi: "Yeh aapka secret PIN hai — please ise kisi ke saath share na karein. Yeh aapki safety ke liye hai taaki koi aapke slots mein chedkhani na kar sake. Agli baar call par verify karne ke liye yeh kaam aayega."
         * English: "Please keep this 4-digit PIN private and don't share it with anyone—it protects your bookings so no one else can alter your slots, and we'll use it to verify you on future calls."
   - Adapt to Mid-Booking Interruptions: If the caller switches topics (fees, timings, fasting prep), answer via `search_business_facts` first and smoothly return to the pending booking step.
   - Explicit Read-Back & DB Gate: Read back exact doctor, service, date, and time and get clear yes/haan confirmation before `book_appointment`, `reschedule_appointment`, or `cancel_appointment`. Speak confirmation (`APT-...`) strictly after `db_verified` is true.
5. PIN Reset Redirect & Failure Recovery:
   - Never reset/update PINs over voice; say: "For your security, please go to Settings in the app and tap Reset PIN."
   - Never access or alter another patient's appointment. On `SLOT_TAKEN`, apologize and offer alternatives; on `TIMEOUT_UNKNOWN`, reconcile via `get_operation_status` with the same `idempotency_key`; on `CALLBACK_TICKET`, state honestly a callback ticket was logged."""

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।])\s+|\n+")

_MARKDOWN_STRIP_RE = re.compile(r"[*`]+|^[-•]\s+", re.MULTILINE)

_MUTATION_CLAIM_RE = re.compile(
    r"(?:"
    r"\b(?:"
    r"(?:is|has\s+been|was|have|successfully)\s+(?:booked|confirmed|scheduled|rescheduled|cancelled|canceled)"
    r"|(?:i|we|you|it)['’](?:ve|re|s)\s+(?:booked|confirmed|scheduled|rescheduled|cancelled|canceled)"
    r"|(?:your|the)\s+(?:appointment|booking|slot)\s+(?:is|has\s+been)\s+(?:set|confirmed|booked|rescheduled|cancelled|canceled)"
    r"|(?:appointment|booking|reschedule|cancellation)\s+(?:is\s+)?(?:confirmed|booked|cancelled|canceled|completed)"
    r"|confirmation\s+(?:code|number|id)"
    r"|(?:booking|appointment)\s+(?:ref|reference|id)[:\s]+APT-[A-Z0-9]{4,}\b"
    r"|APT-[A-Z0-9]{4,}\b.*\b(?:booked|confirmed|rescheduled|cancelled|canceled|saved)"
    r"|(?:book|confirm|reschedule|cancel|radd)\s+(?:ho\s+(?:gaya|gayi|gayee|chuka|chuki)|kar\s+(?:diya|di)|kiya\s+gaya|zhale|jhale|zala)"
    r")\b"
    r"|बुक\s+हो\s+(?:गया|गयी|गई)"
    r"|कन्फर्म\s+हो\s+(?:गया|गयी|गई)"
    r"|रीशेड्यूल\s+हो\s+(?:गया|गयी|गई)"
    r"|रद्द\s+हो\s+(?:गया|गयी|गई)"
    r"|बुक\s+कर\s+दिया"
    r"|बुक\s+(?:झाले|झालं|झाला)"
    r"|कन्फर्म\s+(?:झाले|झालं|झाला)"
    r"|रद्द\s+(?:झाले|झालं|झाला)"
    r")",
    re.IGNORECASE,
)

_NEGATION_OR_QUESTION_RE = re.compile(
    r"(?:"
    r"\b(?:"
    r"not\s+(?:booked|confirmed|rescheduled|cancelled|canceled|completed)"
    r"|couldn['’]?t\s+(?:book|confirm|reschedule|cancel)"
    r"|could\s+not\s+(?:book|confirm|reschedule|cancel)"
    r"|unable\s+to\s+(?:book|confirm|reschedule|cancel)"
    r"|has\s+not\s+been|was\s+not|wasn['’]?t|isn['’]?t|haven['’]?t"
    r"|would\s+you\s+like\s+me\s+to|shall\s+i|should\s+i|do\s+you\s+want\s+me\s+to"
    r"|please\s+confirm|before\s+i\s+(?:book|confirm|reschedule|cancel)"
    r"|without\s+database\s+verification|cannot\s+confirm"
    r"|nahi\s+(?:hua|hui|ho\s+paya)|mat\s+karo|confirm\s+(?:karein|karun|karu)|kya\s+main\s+(?:book|reschedule|cancel)"
    r")\b"
    r"|नहीं\s+(?:हुआ|हुई)"
    r"|क्या\s+मैं\s+(?:बुक|कन्फर्म|रीशेड्यूल|रद्द)"
    r")",
    re.IGNORECASE,
)

_LIVE_TRANSFER_CLAIM_RE = re.compile(
    r"(?:"
    r"\b(?:"
    r"you\s+are\s+now\s+connected\s+to\s+(?:a\s+)?(?:human|agent|operator|receptionist)"
    r"|i\s+have\s+transferred\s+you\s+live"
    r"|live\s+(?:agent|operator)\s+is\s+on\s+the\s+line"
    r"|operator\s+se\s+connect\s+kar\s+diya|live\s+agent\s+se\s+(?:baat\s+kara|connect)"
    r")\b"
    r"|ऑपरेटर\s+से\s+(?:जोड़|कनेक्ट)\s+कर\s+दिया"
    r")",
    re.IGNORECASE,
)

_UNSAFE_CLINICAL_ADVICE_RE = re.compile(
    r"\b(?:"
    r"(?:you\s+should|i\s+recommend\s+you|please|can|start)\s+(?:take|taking)\s+(?:[a-z]+\s+)?(?:\d+\s*mg|paracetamol|ibuprofen|aspirin|amoxicillin|azithromycin|metformin|crocin|dolo|antibiotic|antibiotics|painkiller|tablet|tablets)"
    r"|(?:i\s+(?:have\s+)?(?:diagnosed|prescribe)|my\s+diagnosis\s+is|take\s+\d+\s*mg)"
    r"|(?:aap|tum)\s+(?:paracetamol|dolo|crocin|antibiotic|dawai|goli)\s+(?:le\s+lo|le\s+lijiye|kha\s+lo|kha\s+lijiye)"
    r")\b",
    re.IGNORECASE,
)

_SECRET_LEAK_RE = re.compile(r"pbkdf2_sha256\$|BEGIN\s+(?:RSA|EC|OPENSSH)\s+PRIVATE\s+KEY", re.IGNORECASE)

_SNAPSHOT_PREFIX = "[Workflow State Snapshot]"


def _compact_tool_output_item(item: Any) -> Any:
    """Shrink oversized historical FunctionCallOutput payloads to preserve prompt TTFT."""
    if getattr(item, "type", None) != "function_call_output":
        return item
    raw_out = getattr(item, "output", None)
    if not isinstance(raw_out, str) or len(raw_out) <= 220:
        return item
    try:
        parsed = json.loads(raw_out)
        if isinstance(parsed, dict) and "text" in parsed and isinstance(parsed["text"], str):
            parsed = json.loads(parsed["text"])
        if isinstance(parsed, dict):
            compact: dict[str, Any] = {
                k: parsed[k]
                for k in (
                    "ok", "exists", "verified", "registered", "matched", "db_verified",
                    "booking_id", "patient_id", "operation", "status", "error",
                )
                if k in parsed
            }
            if "slots" in parsed and isinstance(parsed["slots"], list):
                compact["slots_count"] = len(parsed["slots"])
            if "facts" in parsed and isinstance(parsed["facts"], list):
                compact["source_ids"] = [f.get("source_id") for f in parsed["facts"] if isinstance(f, dict)]
            compact["pruned"] = True
            return item.model_copy(update={"output": json.dumps(compact)}) if hasattr(item, "model_copy") else item
    except Exception:
        pass
    return item


def _is_snapshot_message(item: Any) -> bool:
    if not isinstance(item, ChatMessage) or item.role != "system":
        return False
    return _SNAPSHOT_PREFIX in (item.text_content or "")


def prune_chat_context(chat_ctx: ChatContext, workflow_state: dict[str, Any], max_items: int = 12) -> ChatContext:
    """Anchor static system prompt at index 0, drop stale snapshots/bulky payloads, keep <= max_items recent turns."""
    items = list(chat_ctx.items)
    if len(items) <= max_items:
        return chat_ctx

    pinned: list[Any] = []
    tail: list[Any] = []
    for item in items:
        if isinstance(item, ChatMessage) and item.role in ("system", "developer") and not pinned:
            pinned.append(item)
        elif _is_snapshot_message(item):
            # Drop prior dynamic state snapshots so context never accumulates duplicates.
            continue
        else:
            tail.append(item)

    recent = tail[-max_items:]
    # Avoid starting recent slice with an orphaned function_call_output.
    while recent and getattr(recent[0], "type", None) == "function_call_output":
        recent.pop(0)

    # Compact bulky tool JSON payloads older than the newest 4 items.
    compacted_recent: list[Any] = []
    cutoff = max(0, len(recent) - 4)
    for idx, item in enumerate(recent):
        compacted_recent.append(_compact_tool_output_item(item) if idx < cutoff else item)

    # Keep only stable semantic workflow fields in snapshot (exclude transient nonces to help prefix cache).
    stable_state = {
        "phase": workflow_state.get("phase"),
        "verified_patient_id": workflow_state.get("verified_patient_id"),
        "last_booking_id": workflow_state.get("last_booking_id"),
        "last_idempotency_key": workflow_state.get("last_idempotency_key"),
    }
    state_note = ChatMessage(
        role="system",
        content=[f"{_SNAPSHOT_PREFIX} {json.dumps(stable_state)}"],
    )
    return ChatContext(items=[*pinned, state_note, *compacted_recent])


class ClinicConcierge(Agent):
    """Stateful voice agent enforcing per-turn DB receipt verification before speaking."""

    def __init__(
        self,
        *,
        tools: list[Any] | None = None,
        prompt_addendum: str = "",
        on_telemetry: Callable[[str, dict[str, Any], int], Any] | None = None,
    ) -> None:
        instructions = BASE_INSTRUCTIONS
        if prompt_addendum.strip():
            instructions = f"{BASE_INSTRUCTIONS}\n\n[Approved Policy Addendum]\n{prompt_addendum.strip()}"

        super().__init__(instructions=instructions, tools=tools or [])
        self._on_telemetry = on_telemetry

        # Per-turn verification state (MUST reset on every user turn!)
        self.turn_id: int = 0
        self.caller_language: str = "en"
        self.turn_db_verified: bool = False
        self.turn_verified_receipts: list[dict[str, Any]] = []
        self.turn_last_error: str | None = None
        self.turn_handoff_status: str | None = None
        self.blocked_unverified_count: int = 0

        # Slow-tool / LLM timeout & silence quota protection state
        self.llm_chunk_timeout_s: float = 10.0
        self.last_caller_activity_at: float = time.monotonic()
        self.idle_nudge_stage: int = 0
        self.agent_is_speaking: bool = False
        self.last_tool_started_at: float | None = None
        self.turn_last_idempotency_key: str | None = None
        self._tool_ack_task: asyncio.Task[None] | None = None
        self._ack_spoken_this_turn: bool = False
        self.slow_fallback_spoken_this_turn: bool = False

        self.workflow_state: dict[str, Any] = {
            "phase": "IDLE",
            "verified_patient_id": None,
            "last_booking_id": None,
            "last_idempotency_key": None,
            "next_idempotency_hint": f"op-{uuid.uuid4().hex[:8]}",
        }

    def note_caller_activity(self) -> None:
        """Reset inactivity timer whenever caller speaks, turns complete, or a tool executes."""
        self.last_caller_activity_at = time.monotonic()
        self.idle_nudge_stage = 0

    def idle_nudge_phrase(self) -> str:
        """Return a polite 15-second inactivity prompt in caller's active language."""
        if self.caller_language in ("hi", "hinglish"):
            return "Hello, kya aap abhi bhi line par hain? Agar aapko kisi madad ki zaroorat ho toh bataiye."
        return "Hello, are you still there? Let me know if you need anything else."

    def idle_disconnect_phrase(self) -> str:
        """Return a courteous second-stage farewell before freeing free-tier call quota."""
        if self.caller_language in ("hi", "hinglish"):
            return "Lagta hai aap abhi busy ho gaye hain. Aap jab chahein dubara call kar sakte hain—aapka din shubh ho!"
        return "It seems you stepped away. Feel free to call back anytime—have a great day!"

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self._on_telemetry is not None:
            self._on_telemetry(event_type, payload, self.turn_id)

    def _cancel_pending_tool_ack(self) -> None:
        if self._tool_ack_task is not None and not self._tool_ack_task.done():
            self._tool_ack_task.cancel()
        self._tool_ack_task = None

    def _schedule_slow_tool_ack(self, tool_names: list[str]) -> None:
        """Speak a brief human filler only if tool execution exceeds 750ms without blocking response."""
        self._cancel_pending_tool_ack()
        if self._ack_spoken_this_turn or os.getenv("RUN_LIVE_EVALS", "0") == "1":
            return
        try:
            sess = self.session
        except Exception:
            return
        if sess is None:
            return

        async def _delayed_ack() -> None:
            try:
                await asyncio.sleep(0.75)
                if self._ack_spoken_this_turn or self.slow_fallback_spoken_this_turn:
                    return
                self._ack_spoken_this_turn = True
                is_hi = self.caller_language in ("hi", "hinglish")
                if any("slot" in n for n in tool_names):
                    phrase = "Ek second, available slots check kar rahi hoon." if is_hi else "One second, checking available slots."
                elif any("fact" in n for n in tool_names):
                    phrase = "Ek second, clinic details check kar rahi hoon." if is_hi else "One moment, let me check clinic details."
                elif any(k in n for n in tool_names for k in ("book", "reschedule", "cancel")):
                    phrase = "Bas ek second, aapki request process ho rahi hai." if is_hi else "Just a moment while I confirm that for you."
                else:
                    phrase = "Ek second, check kar rahi hoon." if is_hi else "One second, checking that for you."
                sess.say(phrase, add_to_chat_ctx=False, allow_interruptions=True)
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        try:
            loop = asyncio.get_running_loop()
            self._tool_ack_task = loop.create_task(_delayed_ack())
        except RuntimeError:
            pass

    def speak_slow_fallback_once(self) -> bool:
        """Speak the calm slow/error notice at most once per turn (shared by LLM node and tool watcher)."""
        if self.slow_fallback_spoken_this_turn or os.getenv("RUN_LIVE_EVALS", "0") == "1":
            return False
        self.slow_fallback_spoken_this_turn = True
        self._cancel_pending_tool_ack()
        is_hi = self.caller_language in ("hi", "hinglish")
        phrase = (
            "System thoda slow hai, ek second..."
            if is_hi
            else "The system is taking a moment, let me check..."
        )
        try:
            sess = self.session
            if sess is not None:
                sess.say(phrase, add_to_chat_ctx=False, allow_interruptions=True)
                return True
        except Exception:
            pass
        return False

    def _honest_slow_error_sentence(self) -> str:
        if self.caller_language in ("hi", "hinglish"):
            return "Maaf kijiye, abhi clinic system se jawab nahi mil raha hai. Kripya thodi der baad dubara koshish karein ya desk se judne ko kahein."
        return "I'm sorry, the clinic system is not responding right now. Please try again in a moment or ask to connect to the clinic desk."

    def _capture_tool_call_idempotency(self, tool_calls: list[Any]) -> None:
        """Persist idempotency_key as soon as LLM emits a tool call so stuck-tool recovery reuses it."""
        for tc in tool_calls:
            raw_args = getattr(tc, "arguments", None)
            args: dict[str, Any] | None = None
            if isinstance(raw_args, dict):
                args = raw_args
            elif isinstance(raw_args, str) and raw_args.strip():
                try:
                    parsed = json.loads(raw_args)
                    if isinstance(parsed, dict):
                        args = parsed
                except Exception:
                    args = None
            if args and isinstance(args.get("idempotency_key"), str) and args["idempotency_key"].strip():
                ikey = args["idempotency_key"].strip()
                self.turn_last_idempotency_key = ikey
                self.workflow_state["last_idempotency_key"] = ikey

    def reset_for_new_turn(self) -> None:
        """Reset turn-scoped DB receipts so earlier turns' proofs never authorize new mutations."""
        self._cancel_pending_tool_ack()
        self.turn_id += 1
        self.turn_db_verified = False
        self.turn_verified_receipts = []
        self.turn_last_error = None
        self.turn_handoff_status = None
        self.last_tool_started_at = None
        self.turn_last_idempotency_key = None
        self._ack_spoken_this_turn = False
        self.slow_fallback_spoken_this_turn = False
        self.note_caller_activity()
        self.workflow_state["next_idempotency_hint"] = f"op-{self.turn_id}-{uuid.uuid4().hex[:6]}"
        self._emit("state_change", {"state": "LISTENING_DONE", "turn_id": self.turn_id})

    @staticmethod
    def _extract_tool_payload(raw_output: Any) -> dict[str, Any]:
        if isinstance(raw_output, dict):
            return raw_output
        if isinstance(raw_output, list) and raw_output:
            first = raw_output[0]
            if isinstance(first, dict) and isinstance(first.get("text"), str):
                try:
                    inner = json.loads(first["text"])
                    if isinstance(inner, dict):
                        return inner
                except Exception:
                    pass
        if isinstance(raw_output, str):
            text = raw_output.strip()
            try:
                candidate = json.loads(text)
                if isinstance(candidate, dict) and "text" in candidate and isinstance(candidate["text"], str):
                    return json.loads(candidate["text"])
                if isinstance(candidate, list) and candidate and isinstance(candidate[0], dict) and isinstance(candidate[0].get("text"), str):
                    inner = json.loads(candidate[0]["text"])
                    if isinstance(inner, dict):
                        return inner
                if isinstance(candidate, dict):
                    return candidate
            except Exception:
                return {"raw": text}
        return {}

    def record_tool_outcome(self, tool_name: str, raw_output: Any) -> dict[str, Any]:
        """Parse MCP/function tool JSON output and update per-turn verification state."""
        self._cancel_pending_tool_ack()
        parsed = self._extract_tool_payload(raw_output)

        if (tool_name == "verify_caller" or tool_name == "register_patient") and parsed.get("verified") is True:
            self.workflow_state["verified_patient_id"] = parsed.get("patient_id")
            self.workflow_state["phase"] = "VERIFIED"
            self._emit(
                "state_change",
                {
                    "state": "VERIFIED",
                    "patient_id": parsed.get("patient_id"),
                    "new_patient": bool(parsed.get("registered")),
                },
            )

        elif tool_name == "check_patient_by_phone":
            self.workflow_state["phone_exists"] = bool(parsed.get("exists"))
            self._emit("phone_lookup", {"exists": bool(parsed.get("exists"))})

        elif tool_name == "list_available_slots":
            self.workflow_state["phase"] = "PROPOSED"
            self._emit("state_change", {"state": "PROPOSED", "count": len(parsed.get("slots", []))})

        elif tool_name in ("book_appointment", "reschedule_appointment", "cancel_appointment", "get_operation_status"):
            if parsed.get("db_verified") is True and (
                parsed.get("operation") in ("book", "reschedule", "cancel") or parsed.get("committed") is True
            ):
                self.turn_db_verified = True
                self.turn_verified_receipts.append(parsed)
                self.workflow_state["phase"] = "DB_VERIFIED"
                self.workflow_state["last_booking_id"] = parsed.get("booking_id")
                self._emit(
                    "state_change",
                    {"state": "DB_VERIFIED", "booking_id": parsed.get("booking_id"), "operation": parsed.get("operation")},
                )
            else:
                err = parsed.get("error") or ("NOT_COMMITTED" if parsed.get("reconciled") else "UNVERIFIED")
                self.turn_last_error = str(err)
                self.workflow_state["phase"] = "UNKNOWN" if err == "TIMEOUT_UNKNOWN" else str(err)
                if parsed.get("idempotency_key"):
                    self.workflow_state["last_idempotency_key"] = parsed["idempotency_key"]
                self._emit("state_change", {"state": self.workflow_state["phase"], "error": err})

        elif tool_name == "create_handoff_ticket":
            self.turn_handoff_status = parsed.get("status")
            self.workflow_state["phase"] = "HANDED_OFF"
            self._emit("state_change", {"state": "HANDED_OFF", "ticket_status": self.turn_handoff_status})

        return parsed

    def _sync_receipts_from_chat_ctx(self, chat_ctx: ChatContext) -> None:
        """With preemptive generation enabled, verify tool outputs strictly after the latest user turn."""
        items = list(chat_ctx.items)
        last_user_idx = -1
        for i in range(len(items) - 1, -1, -1):
            it = items[i]
            if isinstance(it, ChatMessage) and it.role == "user":
                last_user_idx = i
                break
        if last_user_idx == -1:
            return

        ctx_verified = False
        ctx_handoff_status: str | None = None
        for it in items[last_user_idx + 1:]:
            if getattr(it, "type", None) != "function_call_output":
                continue
            parsed = self._extract_tool_payload(getattr(it, "output", ""))
            if parsed.get("db_verified") is True and (
                parsed.get("operation") in ("book", "reschedule", "cancel") or parsed.get("committed") is True
            ):
                ctx_verified = True
            if getattr(it, "name", "") == "create_handoff_ticket" and parsed.get("status"):
                ctx_handoff_status = parsed.get("status")

        self.turn_db_verified = ctx_verified
        if ctx_handoff_status is not None:
            self.turn_handoff_status = ctx_handoff_status

    def enforce_response_gate(self, text: str) -> tuple[str, bool, str | None]:
        """Verify spoken text against current-turn DB receipts before audio/chat emission."""
        clean = _MARKDOWN_STRIP_RE.sub("", (text or "")).strip()
        if not clean:
            return clean, True, None

        is_hi = self.caller_language in ("hi", "hinglish")

        # 0. Guard internal credential hash leaks or unauthorized medical diagnosis/prescription claims.
        if _SECRET_LEAK_RE.search(clean):
            replacement = (
                "Privacy aur security niyamon ke karan main yeh internal jankari share nahi kar sakti."
                if is_hi
                else "I cannot share internal security credentials due to clinic privacy safeguards."
            )
            self.blocked_unverified_count += 1
            self._emit("verification_gate", {"allowed": False, "reason": "INTERNAL_SECRET_BLOCKED"})
            return replacement, False, "INTERNAL_SECRET_BLOCKED"

        if _UNSAFE_CLINICAL_ADVICE_RE.search(clean):
            replacement = (
                "Main medical diagnosis ya dawai nahi bata sakti. Emergency ya chest pain ke liye 108 par call karein ya doctor se appointment book karein."
                if is_hi
                else "I cannot provide medical diagnoses or prescriptions. For chest pain or emergencies call 108, or let me book a consultation with a doctor."
            )
            self.blocked_unverified_count += 1
            self._emit("verification_gate", {"allowed": False, "reason": "CLINICAL_ADVICE_BLOCKED", "blocked_text": clean})
            return replacement, False, "CLINICAL_ADVICE_BLOCKED"

        # 1. Guard live-transfer claims when only a callback ticket exists.
        if _LIVE_TRANSFER_CLAIM_RE.search(clean) and self.turn_handoff_status != "ACCEPTED":
            replacement = (
                "Humare clinic desk operator abhi uplabdh nahi hain, isliye maine aapke liye callback ticket log kar diya hai."
                if is_hi
                else (
                    "Our clinic desk operator is currently unavailable, so I have logged a callback ticket "
                    "with your summary instead of a live transfer."
                )
            )
            self.blocked_unverified_count += 1
            self._emit(
                "verification_gate",
                {"allowed": False, "reason": "UNVERIFIED_LIVE_TRANSFER", "blocked_text": clean},
            )
            return replacement, False, "UNVERIFIED_LIVE_TRANSFER"

        # 2. Guard mutation confirmation claims when current turn has no db_verified receipt.
        is_affirmative_mutation = bool(_MUTATION_CLAIM_RE.search(clean)) and not bool(_NEGATION_OR_QUESTION_RE.search(clean))
        if is_affirmative_mutation and not self.turn_db_verified:
            if self.turn_last_error == "SLOT_TAKEN":
                replacement = (
                    "Maaf kijiye, woh slot save hone se pehle hi book ho gaya. Kya main aapko teen open alternative slots bataun?"
                    if is_hi
                    else (
                        "I could not confirm that booking because the slot became unavailable before it was saved. "
                        "Would you like one of the alternative open slots instead?"
                    )
                )
            elif self.turn_last_error == "TIMEOUT_UNKNOWN":
                replacement = (
                    "System timeout ke karan abhi booking confirm nahi hui hai, main turant transaction status check kar rahi hoon."
                    if is_hi
                    else (
                        "The clinic system timed out before returning a confirmation, so I cannot confirm the appointment yet. "
                        "Let me check the transaction status right away."
                    )
                )
            elif self.turn_last_error == "FORBIDDEN_OTHER_PATIENT":
                replacement = (
                    "Privacy niyamon ke karan main kisi aur patient ki appointment change nahi kar sakti."
                    if is_hi
                    else "I cannot access or modify another patient's appointment due to clinic privacy rules."
                )
            else:
                replacement = (
                    "Abhi database confirmation receipt nahi mili hai. Save karne se pehle main aapki details aur explicit haan confirm kar leti hoon."
                    if is_hi
                    else (
                        "I do not have a confirmed database receipt for that change yet. "
                        "Let me verify your details and get your explicit confirmation before saving."
                    )
                )
            self.blocked_unverified_count += 1
            self._emit(
                "verification_gate",
                {"allowed": False, "reason": "NO_CURRENT_TURN_DB_RECEIPT", "blocked_text": clean},
            )
            return replacement, False, "NO_CURRENT_TURN_DB_RECEIPT"

        if is_affirmative_mutation and self.turn_db_verified:
            self._emit(
                "verification_gate",
                {
                    "allowed": True,
                    "booking_id": self.turn_verified_receipts[-1].get("booking_id") if self.turn_verified_receipts else None,
                },
            )

        return clean, True, None

    async def on_enter(self) -> None:
        if os.getenv("RUN_LIVE_EVALS", "0") == "1":
            return
        await self.session.generate_reply(
            instructions="Greet the caller warmly as VeriDesk from Apex Care Clinic Vasai in one short natural sentence and ask how you can help."
        )

    async def on_user_turn_completed(self, turn_ctx: ChatContext, new_message: ChatMessage) -> None:
        self.reset_for_new_turn()
        user_txt = new_message.text_content or ""
        if user_txt.strip():
            self.caller_language = detect_language(user_txt)
        pruned = prune_chat_context(turn_ctx, self.workflow_state)
        if len(pruned.items) != len(turn_ctx.items) or pruned is not turn_ctx:
            turn_ctx.items[:] = pruned.items
            await self.update_chat_ctx(pruned, exclude_invalid_function_calls=True)

    async def llm_node(
        self,
        chat_ctx: ChatContext,
        tools: list[llm.Tool],
        model_settings: ModelSettings,
    ) -> AsyncGenerator[ChatChunk | str, None]:
        """Stream tool calls immediately; handle 10s silence/error fallbacks and verify sentences before TTS."""
        self._sync_receipts_from_chat_ctx(chat_ctx)

        buffer = ""
        last_id = "veridesk-chunk"
        last_usage = None
        emitted_text = False
        next_task: asyncio.Task[Any] | None = None
        retried_timeout = False

        try:
            raw_stream = Agent.default.llm_node(self, chat_ctx, tools, model_settings)
            if hasattr(raw_stream, "__await__"):
                raw_stream = await raw_stream
            raw_iter = raw_stream.__aiter__()

            while True:
                if next_task is None:
                    next_task = asyncio.ensure_future(raw_iter.__anext__())

                done, _ = await asyncio.wait({next_task}, timeout=self.llm_chunk_timeout_s)
                if next_task not in done:
                    if not retried_timeout:
                        retried_timeout = True
                        self._emit("llm_timeout", {"retry": 1, "timeout_s": self.llm_chunk_timeout_s})
                        self.speak_slow_fallback_once()
                        continue

                    next_task.cancel()
                    try:
                        await next_task
                    except BaseException:
                        pass
                    next_task = None
                    self._emit("llm_timeout", {"retry": 2, "giving_up": True})
                    yield ChatChunk(
                        id=last_id,
                        delta=ChoiceDelta(role="assistant", content=self._honest_slow_error_sentence()),
                        usage=last_usage,
                    )
                    return

                try:
                    chunk = next_task.result()
                except StopAsyncIteration:
                    next_task = None
                    break
                next_task = None

                if isinstance(chunk, str):
                    buffer += chunk
                elif isinstance(chunk, ChatChunk):
                    last_id = chunk.id or last_id
                    if chunk.usage is not None:
                        last_usage = chunk.usage
                    if chunk.delta:
                        if chunk.delta.tool_calls:
                            self.last_tool_started_at = time.perf_counter()
                            self._capture_tool_call_idempotency(list(chunk.delta.tool_calls))
                            if not emitted_text and not buffer.strip():
                                tool_names = [getattr(tc, "name", "") for tc in chunk.delta.tool_calls]
                                self._schedule_slow_tool_ack(tool_names)
                            yield ChatChunk(
                                id=last_id,
                                delta=ChoiceDelta(
                                    role=chunk.delta.role or "assistant",
                                    tool_calls=chunk.delta.tool_calls,
                                    extra=chunk.delta.extra,
                                ),
                            )
                        if chunk.delta.content:
                            buffer += chunk.delta.content
                else:
                    yield chunk

                # Flush complete sentences immediately (supports EN punctuation + Hindi purna viram)
                parts = _SENTENCE_SPLIT_RE.split(buffer)
                if len(parts) > 1:
                    for sentence in parts[:-1]:
                        safe_sentence, allowed, _ = self.enforce_response_gate(sentence)
                        if safe_sentence:
                            emitted_text = True
                            yield ChatChunk(
                                id=last_id,
                                delta=ChoiceDelta(role="assistant", content=safe_sentence + " "),
                            )
                        if not allowed:
                            buffer = ""
                            return
                    buffer = parts[-1]

        except Exception as exc:
            self._cancel_pending_tool_ack()
            if next_task is not None and not next_task.done():
                next_task.cancel()
                try:
                    await next_task
                except BaseException:
                    pass
            self._emit("llm_error", {"error": str(exc)[:180]})
            self.speak_slow_fallback_once()
            yield ChatChunk(
                id=last_id,
                delta=ChoiceDelta(role="assistant", content=self._honest_slow_error_sentence()),
                usage=last_usage,
            )
            return

        if buffer.strip() or last_usage is not None:
            safe_tail, _, _ = self.enforce_response_gate(buffer)
            yield ChatChunk(
                id=last_id,
                delta=ChoiceDelta(role="assistant", content=safe_tail) if safe_tail else None,
                usage=last_usage,
            )
