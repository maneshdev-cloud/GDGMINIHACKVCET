"""ClinicConcierge agent: pruned context, per-turn reset, and Response Verification Gate."""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import AsyncGenerator, Callable
from typing import Any

from livekit.agents import Agent, llm
from livekit.agents.llm import ChatChunk, ChatContext, ChatMessage, ChoiceDelta
from livekit.agents.voice.agent import ModelSettings

BASE_INSTRUCTIONS = """You are VeriDesk, the voice concierge for Apex Care Clinic in Vasai.
Follow these strict operational rules on EVERY turn:
1. Keep spoken responses natural, warm, and concise (1 to 2 short sentences, no markdown or bullet symbols).
2. Ground all clinic hours, services, fees, preparation rules, location, and policies ONLY in `search_business_facts`. If `matched` is false, say clearly that you don't have verified clinic information on that and offer to connect them to the clinic desk. Never invent facts.
3. For any appointment lookup, booking, rescheduling, or cancellation, first verify caller identity using `verify_caller` (10-digit phone number + 4-digit PIN). Never attempt to look up or alter another person's appointment.
4. Before calling `book_appointment`, `reschedule_appointment`, or `cancel_appointment`:
   - Fetch real options with `list_available_slots` or `list_my_appointments`.
   - Read back the exact doctor, service, day/date, and time in IST, and ask for clear explicit confirmation (treat vague "mm-hmm" as needing explicit "yes").
   - Pass an opaque `slot_id` from `list_available_slots` and a unique `idempotency_key`.
5. Proof Before Promise: NEVER say an appointment is booked, rescheduled, or cancelled unless the tool returned `db_verified: true`.
   - If a tool returns `SLOT_TAKEN`, explain honestly and offer the returned `alternatives`.
   - If a tool returns `TIMEOUT_UNKNOWN`, do NOT say it succeeded and do NOT retry a new booking—immediately call `get_operation_status` with the same `idempotency_key` to verify whether it committed.
   - If `create_handoff_ticket` returns `CALLBACK_TICKET`, tell the caller a callback ticket was logged because the desk operator is offline—never claim they were transferred live.
6. Understand Hinglish naturally and clarify relative dates (like "kal", "parso") explicitly as Day + Date + AM/PM."""

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")

_MUTATION_CLAIM_RE = re.compile(
    r"\b(?:"
    r"(?:is|has\s+been|was|have|successfully)\s+(?:booked|confirmed|scheduled|rescheduled|cancelled|canceled)"
    r"|(?:i|we|you|it)['’](?:ve|re|s)\s+(?:booked|confirmed|scheduled|rescheduled|cancelled|canceled)"
    r"|(?:your|the)\s+(?:appointment|booking|slot)\s+(?:is|has\s+been)\s+(?:set|confirmed|booked|rescheduled|cancelled|canceled)"
    r"|(?:appointment|booking|reschedule|cancellation)\s+(?:is\s+)?(?:confirmed|booked|cancelled|canceled|completed)"
    r"|confirmation\s+(?:code|number|id)"
    r"|APT-[A-Z0-9]{4,}\b.*\b(?:booked|confirmed|rescheduled|cancelled|canceled)"
    r")\b",
    re.IGNORECASE,
)

_NEGATION_OR_QUESTION_RE = re.compile(
    r"\b(?:"
    r"not\s+(?:booked|confirmed|rescheduled|cancelled|canceled|completed)"
    r"|couldn['’]?t\s+(?:book|confirm|reschedule|cancel)"
    r"|could\s+not\s+(?:book|confirm|reschedule|cancel)"
    r"|unable\s+to\s+(?:book|confirm|reschedule|cancel)"
    r"|has\s+not\s+been|was\s+not|wasn['’]?t|isn['’]?t|haven['’]?t"
    r"|would\s+you\s+like\s+me\s+to|shall\s+i|should\s+i|do\s+you\s+want\s+me\s+to"
    r"|please\s+confirm|before\s+i\s+(?:book|confirm|reschedule|cancel)"
    r"|without\s+database\s+verification|cannot\s+confirm"
    r")\b",
    re.IGNORECASE,
)

_LIVE_TRANSFER_CLAIM_RE = re.compile(
    r"\b(?:"
    r"you\s+are\s+now\s+connected\s+to\s+(?:a\s+)?(?:human|agent|operator|receptionist)"
    r"|i\s+have\s+transferred\s+you\s+live"
    r"|live\s+(?:agent|operator)\s+is\s+on\s+the\s+line"
    r")\b",
    re.IGNORECASE,
)


def prune_chat_context(chat_ctx: ChatContext, workflow_state: dict[str, Any], max_items: int = 12) -> ChatContext:
    """Keep system instructions, compact workflow state summary, and recent turns (<= ~6 turns)."""
    items = list(chat_ctx.items)
    if len(items) <= max_items:
        return chat_ctx

    pinned: list[Any] = []
    tail: list[Any] = []
    for item in items:
        if isinstance(item, ChatMessage) and item.role in ("system", "developer") and not pinned:
            pinned.append(item)
        else:
            tail.append(item)

    recent = tail[-max_items:]
    # Avoid starting recent slice with an orphaned function_call_output.
    while recent and getattr(recent[0], "type", None) == "function_call_output":
        recent.pop(0)

    state_note = ChatMessage(
        role="system",
        content=[f"[Workflow State Snapshot] {json.dumps(workflow_state)}"],
    )
    return ChatContext(items=[*pinned, state_note, *recent])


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
        self.turn_db_verified: bool = False
        self.turn_verified_receipts: list[dict[str, Any]] = []
        self.turn_last_error: str | None = None
        self.turn_handoff_status: str | None = None
        self.blocked_unverified_count: int = 0

        self.workflow_state: dict[str, Any] = {
            "phase": "IDLE",
            "verified_patient_id": None,
            "last_booking_id": None,
            "last_idempotency_key": None,
            "next_idempotency_hint": f"op-{uuid.uuid4().hex[:8]}",
        }

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self._on_telemetry is not None:
            self._on_telemetry(event_type, payload, self.turn_id)

    def reset_for_new_turn(self) -> None:
        """Reset turn-scoped DB receipts so earlier turns' proofs never authorize new mutations."""
        self.turn_id += 1
        self.turn_db_verified = False
        self.turn_verified_receipts = []
        self.turn_last_error = None
        self.turn_handoff_status = None
        self.workflow_state["next_idempotency_hint"] = f"op-{self.turn_id}-{uuid.uuid4().hex[:6]}"
        self._emit("state_change", {"state": "LISTENING_DONE", "turn_id": self.turn_id})

    def record_tool_outcome(self, tool_name: str, raw_output: Any) -> dict[str, Any]:
        """Parse MCP/function tool JSON output and update per-turn verification state."""
        parsed: dict[str, Any] = {}
        if isinstance(raw_output, dict):
            parsed = raw_output
        elif isinstance(raw_output, str):
            text = raw_output.strip()
            try:
                candidate = json.loads(text)
                if isinstance(candidate, dict) and "text" in candidate and isinstance(candidate["text"], str):
                    parsed = json.loads(candidate["text"])
                elif isinstance(candidate, dict):
                    parsed = candidate
            except Exception:
                parsed = {"raw": text}

        if tool_name == "verify_caller" and parsed.get("verified") is True:
            self.workflow_state["verified_patient_id"] = parsed.get("patient_id")
            self.workflow_state["phase"] = "VERIFIED"
            self._emit("state_change", {"state": "VERIFIED", "patient_id": parsed.get("patient_id")})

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

    def enforce_response_gate(self, text: str) -> tuple[str, bool, str | None]:
        """Verify spoken text against current-turn DB receipts before audio/chat emission."""
        clean = (text or "").strip()
        if not clean:
            return clean, True, None

        # 1. Guard live-transfer claims when only a callback ticket exists.
        if _LIVE_TRANSFER_CLAIM_RE.search(clean) and self.turn_handoff_status != "ACCEPTED":
            replacement = (
                "Our clinic desk operator is currently unavailable, so I have logged a callback ticket "
                "with your summary instead of a live transfer."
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
                    "I could not confirm that booking because the slot became unavailable before it was saved. "
                    "Would you like one of the alternative open slots instead?"
                )
            elif self.turn_last_error == "TIMEOUT_UNKNOWN":
                replacement = (
                    "The clinic system timed out before returning a confirmation, so I cannot confirm the appointment yet. "
                    "Let me check the transaction status right away."
                )
            elif self.turn_last_error == "FORBIDDEN_OTHER_PATIENT":
                replacement = "I cannot access or modify another patient's appointment due to clinic privacy rules."
            else:
                replacement = (
                    "I do not have a confirmed database receipt for that change yet. "
                    "Let me verify your details and get your explicit confirmation before saving."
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
            instructions="Greet the caller warmly as VeriDesk from Apex Care Clinic Vasai in one short sentence and ask how you can help."
        )

    async def on_user_turn_completed(self, turn_ctx: ChatContext, new_message: ChatMessage) -> None:
        self.reset_for_new_turn()
        pruned = prune_chat_context(turn_ctx, self.workflow_state)
        turn_ctx.items[:] = pruned.items
        await self.update_chat_ctx(pruned, exclude_invalid_function_calls=True)

    async def llm_node(
        self,
        chat_ctx: ChatContext,
        tools: list[llm.Tool],
        model_settings: ModelSettings,
    ) -> AsyncGenerator[ChatChunk | str, None]:
        """Stream tool calls immediately; verify complete sentences before passing to TTS/chat."""
        buffer = ""
        last_id = "veridesk-chunk"
        last_usage = None

        raw_stream = Agent.default.llm_node(self, chat_ctx, tools, model_settings)
        if hasattr(raw_stream, "__await__"):
            raw_stream = await raw_stream

        async for chunk in raw_stream:
            if isinstance(chunk, str):
                buffer += chunk
            elif isinstance(chunk, ChatChunk):
                last_id = chunk.id or last_id
                if chunk.usage is not None:
                    last_usage = chunk.usage
                if chunk.delta:
                    if chunk.delta.tool_calls:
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

            # Flush complete sentences as soon as punctuation arrives so latency stays low.
            parts = _SENTENCE_SPLIT_RE.split(buffer)
            if len(parts) > 1:
                for sentence in parts[:-1]:
                    safe_sentence, allowed, _ = self.enforce_response_gate(sentence)
                    if safe_sentence:
                        yield ChatChunk(
                            id=last_id,
                            delta=ChoiceDelta(role="assistant", content=safe_sentence + " "),
                        )
                    if not allowed:
                        buffer = ""
                        return
                buffer = parts[-1]

        if buffer.strip() or last_usage is not None:
            safe_tail, _, _ = self.enforce_response_gate(buffer)
            yield ChatChunk(
                id=last_id,
                delta=ChoiceDelta(role="assistant", content=safe_tail) if safe_tail else None,
                usage=last_usage,
            )
