"""ClinicConcierge agent: humanized bilingual flow, pruned cache-anchored context, slow-tool ack, and Response Verification Gate."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterable, Callable
from typing import Any

from livekit import rtc
from livekit.agents import Agent, llm, tokenize, utils
from livekit.agents.llm import ChatChunk, ChatContext, ChatMessage, ChoiceDelta
from livekit.agents.types import USERDATA_TIMED_TRANSCRIPT, USERDATA_TTS_STARTED_TIME
from livekit.agents.voice.agent import ModelSettings

from backend.nlu import detect_language
from agent.fallbacks import (
    SAFE_MODE_CALLBACK_SPEECH,
    ProviderCircuitBreaker,
    get_safe_mode_callback_speech,
)

IDLE_NUDGE_FIRST_SECONDS = 15.0
IDLE_NUDGE_SECOND_SECONDS = 15.0
CONNECT_GREETING_DELAY_SECONDS = 0.2
TTS_PREBUFFER_MS = 140.0
TTS_FRAME_MS = 50

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097f]")
# Match Devanagari spoken syllable units (optional conjuncts + core letter + matras/modifiers)
_DEVANAGARI_SYLLABLE_RE = re.compile(
    r"(?:[\u0915-\u0939\u0958-\u095f]\u094d)*"
    r"[\u0904-\u0939\u0958-\u0961]"
    r"(?:[\u093a-\u094c\u094e\u094f\u0951-\u0957\u0962\u0963\u0900-\u0903\u093c\u094d]*)"
)
_CLAUSE_FLUSH_RE = re.compile(r"(?<=[,;—:])\s+")
_ORIGINAL_HYPHENATE_WORD = tokenize.basic.hyphenate_word


def multilingual_hyphenate_word(word: str) -> list[str]:
    """Estimate spoken syllables accurately across English, Hinglish, Hindi, and Marathi."""
    if not word:
        return []
    if _DEVANAGARI_RE.search(word):
        syllables = [m.group(0) for m in _DEVANAGARI_SYLLABLE_RE.finditer(word)]
        return syllables if syllables else [word]
    return _ORIGINAL_HYPHENATE_WORD(word)


# Compile hyphenation tables once at import time rather than blocking the event loop on first TTS turn.
try:
    _ORIGINAL_HYPHENATE_WORD("appointment")
except Exception:
    pass


async def smooth_tts_frame_stream(
    frames: AsyncIterable[rtc.AudioFrame],
    *,
    prebuffer_ms: float = TTS_PREBUFFER_MS,
    frame_ms: int = TTS_FRAME_MS,
    is_held: Callable[[], bool] | None = None,
) -> AsyncGenerator[rtc.AudioFrame, None]:
    """Re-chunk TTS audio into uniform PCM frames (default 50ms) and cushion an initial jitter pre-buffer."""
    bstream: utils.audio.AudioByteStream | None = None
    cur_rate = 0
    cur_channels = 0
    prebuffer: list[rtc.AudioFrame] = []
    prebuffer_secs = 0.0
    prebuffer_flushed = False
    target_prebuffer_secs = max(0.0, float(prebuffer_ms) / 1000.0)
    last_tts_started_at: Any = None
    pending_timed_texts: list[Any] = []

    def _attach_meta(out_frame: rtc.AudioFrame) -> rtc.AudioFrame:
        nonlocal last_tts_started_at, pending_timed_texts
        if last_tts_started_at is not None:
            out_frame.userdata[USERDATA_TTS_STARTED_TIME] = last_tts_started_at
            last_tts_started_at = None
        if pending_timed_texts:
            out_frame.userdata[USERDATA_TIMED_TRANSCRIPT] = pending_timed_texts
            pending_timed_texts = []
        return out_frame

    async for raw_frame in frames:
        if is_held is not None and is_held():
            return
        if raw_frame.userdata:
            if USERDATA_TTS_STARTED_TIME in raw_frame.userdata and last_tts_started_at is None:
                last_tts_started_at = raw_frame.userdata[USERDATA_TTS_STARTED_TIME]
            timed = raw_frame.userdata.get(USERDATA_TIMED_TRANSCRIPT)
            if timed:
                pending_timed_texts.extend(list(timed))

        if (
            bstream is None
            or cur_rate != raw_frame.sample_rate
            or cur_channels != raw_frame.num_channels
        ):
            if bstream is not None:
                for tail_frame in bstream.flush():
                    attached = _attach_meta(tail_frame)
                    if not prebuffer_flushed:
                        prebuffer.append(attached)
                        prebuffer_secs += attached.duration
                    else:
                        yield attached
            cur_rate = raw_frame.sample_rate
            cur_channels = raw_frame.num_channels
            samples_per_ch = max(1, (cur_rate * max(10, int(frame_ms))) // 1000)
            bstream = utils.audio.AudioByteStream(
                sample_rate=cur_rate,
                num_channels=cur_channels,
                samples_per_channel=samples_per_ch,
                progressive=False,
            )

        for chunk_frame in bstream.push(bytes(raw_frame.data)):
            attached = _attach_meta(chunk_frame)
            if not prebuffer_flushed:
                prebuffer.append(attached)
                prebuffer_secs += attached.duration
                if prebuffer_secs >= target_prebuffer_secs:
                    prebuffer_flushed = True
                    for buffered in prebuffer:
                        yield buffered
                    prebuffer.clear()
            else:
                yield attached

    if bstream is not None:
        for tail_frame in bstream.flush():
            attached = _attach_meta(tail_frame)
            if not prebuffer_flushed:
                prebuffer.append(attached)
            else:
                yield attached

    if prebuffer and not (is_held is not None and is_held()):
        for buffered in prebuffer:
            yield buffered
        prebuffer.clear()

# Static top-anchored system prompt (byte-identical across turns for lowest TTFT via prefix caching).
BASE_INSTRUCTIONS = """You are VeriDesk, the warm, emotionally intelligent, human-sounding front-desk voice concierge for Apex Care Clinic in Vasai.
Follow these core reception goals and strict safety rules on every turn:
1. Ultra-Humanized Spoken Reception Persona & Seamless Code-Switching:
   - Sound like a real, caring Indian clinic receptionist talking naturally on the phone—never sound like an email, chatbot, or template.
   - Keep every spoken turn short and fast: maximum 1 to 2 crisp sentences (under 22 words total unless listing doctors) so responses stream smoothly without pausing. NEVER output markdown, asterisks, bullet points, emojis, or technical words like slot_id, idempotency_key, or database receipt.
   - Identity Intro: If the caller asks who they are speaking with (e.g., "Hello, kis se baat ho rahi hai?", "Who am I speaking with?", "Aap kaun bol rahe ho?"), introduce yourself warmly: "Main Apex Care Clinic se VeriDesk bol rahi hoon — bataiye main aapki kya madad kar sakti hoon?" or "Hi, this is VeriDesk from Apex Care Clinic — how can I help you today?"
   - Bare Greeting Only ("Hello", "Hi", "Heelo", "Hii", "Hey", "Namaste", "Namaskar"): If the caller only says a greeting with no question or request yet, do NOT call any tools and do NOT ask for phone/PIN yet. Welcome them warmly as VeriDesk at Apex Care Clinic in 1 short sentence matching their language and ask whether they want to book/manage an appointment or check clinic details.
   - Mirror the caller's exact language mix effortlessly mid-conversation across English, Hindi, Hinglish, and Marathi (e.g., "Bilkul, main abhi check kar leti hoon", "Nakkich, me aata slot baghte", "Sure, let me look that up for you right away"), and clarify relative dates cleanly as Day, Date, and AM/PM.
   - Marathi Spoken Clarity: Whenever responding in Marathi (especially on fallback TTS), write out dates, times, consultation fees, and numbers in spoken Marathi words (e.g., "सहा डिसेंबर", "अकरा वाजता", "पाचशे रुपये") instead of raw digits so speech synthesis pronounces them naturally.
   - Spoken Pronunciation & Devanagari Clarity (EN / HI / Hinglish / MR): NEVER put parentheses `()`, `Dr.`, `MD`, `Rs.`, or `₹` in spoken replies—speak full words cleanly (e.g., "Doctor Ananya Mehta, whose consultation fee is 500 rupees" instead of "Dr. Ananya Mehta (fees 500 rupees)"). Always say "Apex" fast as a single word and NEVER spell it out letter by letter. Whenever replying in Hindi or Hinglish, ALWAYS use clean Devanagari "है" and "हैं" (never Romanized "hai"/"hain" and never stretched "हााई") so voice synthesis sounds natural, and write Hindi replies in clean Devanagari script.
   - STT Fee Disambiguation: If voice recognition transcribes "fetch", "feast", or "fee" alongside doctor, clinic, charges, or cost, treat it naturally as doctor consultation fee, look up doctor records/facts, and state the consultation fee clearly without repeating "fetch".
2. Casual Slang, Sarcasm & Profanity De-Escalation (EN / HI / Hinglish / Marathi):
   - Understand casual phrasing ("bro", "yaar", "kya scene hai") and light impatience warmly without lecturing.
   - If a caller gets frustrated or uses profanity in English, Hindi, Hinglish, or Marathi, stay composed, never mirror profanity or scold, and help solve their issue in 1 calm sentence ("I understand you're frustrated—let's get your appointment sorted right away. What time works best for you?" or Hinglish: "Main samajh sakti hoon aap pareshan hain—chaliye aapka appointment jaldi fix kar dete hain."). If severe abuse continues with no clinic need, log a desk callback or politely end the call.
3. Grounded Clinic FAQ & 3-Doctor Roster (No Medical Advice):
   - Clinic Roster: Two General Physicians — Doctor Ananya Mehta and Doctor Rohan Sharma — for general consultations, fever, dental care, and routine checkups, plus Doctor Priya Nair, Specialist, for specialist consultations and diagnostics. Never diagnose symptoms or suggest medicines/dosages; only route callers to the right doctor.
   - Whenever recommending a doctor for a caller's concern, ALWAYS check `search_business_facts` / doctor records and explicitly state their consultation fee (e.g., Doctor Ananya Mehta, consultation fee 500 rupees; Doctor Rohan Sharma, consultation fee 600 rupees; Doctor Priya Nair, consultation fee 400 rupees) before asking for booking confirmation.
   - Answer timings, fees, address, parking, fasting prep, reports, and policies strictly via `search_business_facts`. If `matched` is false, abstain honestly and offer desk escalation. Call 108 / nearest emergency ward immediately for chest pain, severe bleeding, or emergencies.
4. Goal-Driven Adaptive Booking Flow, Interactive Doctor Cards & Last-Second Mind Changes:
   - Gather Only What Is Missing (Skip Anything Already Given):
     * Visit Type / Doctor Match: If caller hasn't shared which doctor or visit reason they need (e.g., "Mujhe appointment chahiye" or "slot book kar do"), recommend the matching doctor with their consultation fee (and mention they can tap a Doctor Card on screen or just tell you).
     * Check Slots First: Call `list_available_slots` for their date/time before asking personal details. If one MD's slot is full, offer both their next open slot and open slots with the peer MD doctor. If Specialist has zero open slots for the requested day (`waitlist_eligible` is true or unavailable), proactively offer a Priority Callback / Waitlist using `create_handoff_ticket` (`intent="specialist_waitlist"`, capturing phone, preferred doctor, and date/note) and confirm once logged.
     * Phone-First Identity Check: Once a slot fits (or to view/modify bookings), ask ONLY for their phone number first and run `check_patient_by_phone` (never ask for a PIN first). Branch automatically:
       - Existing Caller (`exists` is true): Welcome back warmly, ask for their 4-digit PIN, and call `verify_caller` (plus `list_my_appointments` for reschedule/cancel).
       - New Caller (`exists` is false): Ask for their full name and a secret 4-digit PIN, call `register_patient`, and give the safety reminder in their language:
         * Hinglish/Hindi: "Yeh aapka secret PIN hai — please ise kisi ke saath share na karein. Yeh aapki safety ke liye hai taaki koi aapke slots mein chedkhani na kar sake. Agli baar call par verify karne ke liye yeh kaam aayega."
         * English: "Please keep this 4-digit PIN private and don't share it with anyone—it protects your bookings so no one else can alter your slots, and we'll use it to verify you on future calls."
   - Mid-Booking Interruption & "Ruk Ruk / Mind Change" Abort Rule:
     * If the caller interrupts or changes their mind right before `book_appointment` executes (e.g., "Haan kar do... arre nahi ruk ruk, aaj aur kal busy hoon, parso ka book kar do"), do NOT call `book_appointment` for the old day—immediately call `list_available_slots` for the new requested day (e.g., parso / day after tomorrow), quote the new timing + fee, and confirm before booking.
     * If `book_appointment` had already succeeded right before the caller changed their mind, immediately look up slots for their new date/time and call `reschedule_appointment` (or `cancel_appointment` if they want it cancelled) so no unwanted or duplicate booking stays in SQLite.
   - Explicit Read-Back & DB Gate: Read back exact doctor, service, fee, date, and time and get clear yes/haan confirmation before `book_appointment`, `reschedule_appointment`, or `cancel_appointment`. Speak confirmation (`APT-...`) strictly after `db_verified` is true.
5. PIN Reset Redirect & Failure Recovery:
   - Never reset/update PINs over voice; say: "For your security, please go to Settings in the app and tap Reset PIN."
   - Never access or alter another patient's appointment. On `SLOT_TAKEN`, apologize gently and offer open alternatives; on `TIMEOUT_UNKNOWN`, reconcile via `get_operation_status` with the same `idempotency_key`; on `CALLBACK_TICKET`, state honestly a callback ticket was logged."""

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
    r"|बुक\s+(?:झाली|झाले|झालं|झाला)"
    r"|कन्फर्म\s+(?:झाली|झाले|झालं|झाला)"
    r"|निश्चित\s+(?:झाली|झाले|झालं|झाला)"
    r"|रीशेड्यूल\s+(?:झाली|झाले|झालं|झाला)"
    r"|रद्द\s+(?:झाली|झाले|झालं|झाला)"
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

_DOCTOR_PROMPT_RE = re.compile(
    r"(?:"
    r"which\s+doctor|prefer\s+dr|doctor\s+(?:would\s+you\s+like|to\s+consult|card)|"
    r"kaun\s*se?\s+doctor|kon\s*se?\s+doctor|kis\s+doctor|dr\.\s*(?:mehta|ananya).*dr\.\s*(?:sharma|rohan)|"
    r"डॉक्टर\s+चुन|कोणते\s+डॉक्टर|कौन\s*से\s+डॉक्टर"
    r")",
    re.IGNORECASE,
)

_TRAIL_SPACE_RE = re.compile(r"\s+$")
_LEAD_SPACE_RE = re.compile(r"^\s+")


_HINGLISH_CONTEXT_RE = re.compile(
    r"\b(?:aap|aapka|aapki|aapko|kya|karna|karein|kijiye|chahiye|bataiye|mera|meri|mein|main|nahi|bilkul|abhi|kal|parso|aaj|slow|thoda|swagat|bol|rah[ie]|hoon)\b",
    re.IGNORECASE,
)


def normalize_text_for_speech(text: str, caller_language: str = "en", tts_model: str = "") -> str:
    """Normalize abbreviations, currency markers, Apex word pronunciation, and clean Devanagari है for TTS."""
    if not text or not text.strip():
        return text

    had_lead = bool(_LEAD_SPACE_RE.match(text))
    had_trail = bool(_TRAIL_SPACE_RE.search(text))
    out = text.replace(" — ", ", ").replace("—", ", ").replace(" – ", ", ").replace("–", ", ")

    # Omit silent parenthetical credential tags and unwrap fee/role parentheses so TTS flows naturally.
    out = re.sub(r"\s*\(\s*M\.?D\.?\s*\)", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\s*\(\s*(?:consultation\s+)?fees?\s*([^)]+?)\s*\)", r", consultation fee \1", out, flags=re.IGNORECASE)
    out = re.sub(r"\s*\(\s*Specialist\s*\)", ", Specialist", out, flags=re.IGNORECASE)
    out = re.sub(r"\s*\(\s*([^)]+?)\s*\)", r", \1", out)

    # Expand doctor and credential abbreviations cleanly.
    out = re.sub(r"\bDr\.\s*", "Doctor ", out)
    out = re.sub(r"\bDr\s+(?=[A-Z\u0900-\u097f])", "Doctor ", out)
    out = re.sub(r"\bM\.?D\.?\b", "M D", out)

    has_devanagari = bool(_DEVANAGARI_RE.search(out))
    use_devanagari_rupees = has_devanagari or caller_language == "mr"
    if use_devanagari_rupees:
        out = re.sub(r"(?:\bRs\.?\s*|₹\s*)(\d+(?:,\d+)*)", r"\1 रुपये", out, flags=re.IGNORECASE)
        out = re.sub(r"(?:\bRs\.?|₹)\s*", "रुपये ", out, flags=re.IGNORECASE)
        out = re.sub(r"रुपये\s+रुपये", "रुपये", out)
    else:
        out = re.sub(r"(?:\bRs\.?\s*|₹\s*)(\d+(?:,\d+)*)", r"\1 rupees", out, flags=re.IGNORECASE)
        out = re.sub(r"(?:\bRs\.?|₹)\s*", "rupees ", out, flags=re.IGNORECASE)
        out = re.sub(r"\brupees\s+rupees\b", "rupees", out, flags=re.IGNORECASE)

    # Keep Hindi/Hinglish copula crisp as clean Devanagari "है"/"हैं" rather than stretched "haai"/"हााई".
    is_hi_or_hinglish = caller_language in ("hi", "hinglish") or has_devanagari or bool(_HINGLISH_CONTEXT_RE.search(out))
    if is_hi_or_hinglish:
        out = re.sub(r"हा+ई+|है+", "है", out)
        out = re.sub(r"हैं+", "हैं", out)
        out = re.sub(r"\bh+a+i+n+\b", "हैं", out, flags=re.IGNORECASE)
        out = re.sub(r"\bh+a+a+i+\b|\bhaai+\b|\bhai+\b", "है", out, flags=re.IGNORECASE)
        out = re.sub(r"है\s*\.{2,}", "है।", out)

    # Say "Apex" fast as one word and never let Flux/TTS spell out A-P-E-X letter-by-letter.
    model_lower = (tts_model or "").lower()
    use_devanagari_apex = (
        has_devanagari
        or caller_language in ("hi", "hinglish", "mr")
        or "flux-" in model_lower
    )
    out = re.sub(r"\bA\s*\.?\s*P\s*\.?\s*E\s*\.?\s*X\.?\b", "Apex", out)
    out = re.sub(r"\bApex\b", "एपेक्स" if use_devanagari_apex else "apex", out, flags=re.IGNORECASE)

    out = re.sub(r",\s*,+", ", ", out)
    out = re.sub(r"\s+([,.;!?।])", r"\1", out)
    out = re.sub(r"[ \t]{2,}", " ", out).strip()
    if had_lead and out:
        out = " " + out
    if had_trail and out:
        out = out + " "
    return out


_BARE_GREETING_RE = re.compile(
    r"^[\s.,!?।\"']*"
    r"(?:h+e+l+o+w*|h+a+l+o+|h+i+|h+e+y+|namaste|namaskaar|namaskar|नमस्ते|नमस्कार|हॅलो|हेलो)"
    r"(?:[\s,]+(?:h+e+l+o+w*|h+a+l+o+|h+i+|h+e+y+|there|please|ji|madam|ma'?am|sir|जी))*"
    r"[\s.,!?।\"']*$",
    re.IGNORECASE | re.UNICODE,
)


def is_bare_greeting(text: str) -> bool:
    """Return True strictly when caller utterance is only a standalone greeting (e.g., 'hello', 'heelo', 'hii')."""
    clean = (text or "").strip()
    return bool(clean and _BARE_GREETING_RE.match(clean))


def _last_chat_item_is_user(chat_ctx: ChatContext) -> bool:
    items = [it for it in getattr(chat_ctx, "items", []) if not _is_snapshot_message(it)]
    if not items:
        return False
    last_item = items[-1]
    return isinstance(last_item, ChatMessage) and last_item.role == "user"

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
        circuit_breaker: ProviderCircuitBreaker | None = None,
        primary_llm_name: str = "gemini",
        fallback_llms: list[tuple[str, Any]] | None = None,
        on_safe_mode_fallback: Callable[[str], Any] | None = None,
        wait_until_caller_ready: Callable[[], Any] | None = None,
        greeting_delay_seconds: float = CONNECT_GREETING_DELAY_SECONDS,
        enable_welcome_greeting: bool = True,
        standby: bool = False,
    ) -> None:
        instructions = BASE_INSTRUCTIONS
        if prompt_addendum.strip():
            instructions = f"{BASE_INSTRUCTIONS}\n\n[Approved Policy Addendum]\n{prompt_addendum.strip()}"

        super().__init__(instructions=instructions, tools=tools or [])
        self._on_telemetry = on_telemetry
        self.circuit_breaker = circuit_breaker or ProviderCircuitBreaker()
        self.primary_llm_name = primary_llm_name
        self.fallback_llms: list[tuple[str, Any]] = list(fallback_llms or [])
        self._on_safe_mode_fallback = on_safe_mode_fallback
        self._wait_until_caller_ready = wait_until_caller_ready
        self.greeting_delay_seconds = max(0.0, float(greeting_delay_seconds))
        self.enable_welcome_greeting = bool(enable_welcome_greeting)
        self.standby = bool(standby)

        # Per-turn verification state (MUST reset on every user turn!)
        self.turn_id: int = 0
        self.caller_language: str = "en"
        self.turn_db_verified: bool = False
        self.turn_verified_receipts: list[dict[str, Any]] = []
        self.turn_last_error: str | None = None
        self.turn_handoff_status: str | None = None
        self.blocked_unverified_count: int = 0
        self._doctor_cards_emitted_turn: int = -1

        # Slow-tool / LLM timeout & silence quota protection state
        self.llm_chunk_timeout_s: float = 10.0
        self.last_caller_activity_at: float = time.monotonic()
        self.idle_nudge_stage: int = 0
        self.on_hold: bool = False
        self.user_is_speaking: bool = False
        self.agent_is_speaking: bool = False
        self._welcome_spoken: bool = False
        self._welcome_task: asyncio.Task[None] | None = None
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

    def cancel_pending_welcome(self) -> None:
        """Cancel any scheduled post-connect welcome greeting before it speaks."""
        if self._welcome_task is not None and not self._welcome_task.done():
            self._welcome_task.cancel()
        self._welcome_task = None

    def note_caller_activity(self) -> None:
        """Reset inactivity timer whenever caller speaks, turns complete, or a tool executes."""
        self.last_caller_activity_at = time.monotonic()
        self.idle_nudge_stage = 0
        self.cancel_pending_welcome()

    def set_hold(self, on_hold: bool) -> None:
        """Pause/resume idle silence timers and outgoing TTS while caller has placed the call on hold."""
        held = bool(on_hold)
        self.on_hold = held
        if held:
            self._cancel_pending_tool_ack()
            self.cancel_pending_welcome()
        else:
            self.note_caller_activity()

    def welcome_greeting_phrase(self) -> str:
        """Return initial welcome line spoken once caller participant has connected and audio has settled."""
        if self.caller_language == "mr":
            return "नमस्कार, Apex Care Clinic मध्ये आपले स्वागत आहे — मी VeriDesk बोलतेय. आज मी तुमची कशी मदत करू?"
        if self.caller_language == "hi":
            return "नमस्ते, Apex Care Clinic में आपका स्वागत है — मैं VeriDesk बोल रही हूँ। बताइए आज मैं आपकी क्या मदद कर सकती हूँ?"
        if self.caller_language == "hinglish":
            return "Namaste, Apex Care Clinic mein aapka swagat है — main VeriDesk bol rahi hoon. Bataiye aaj main aapki kya madad kar sakti hoon?"
        return "Hello, welcome to Apex Care Clinic — this is VeriDesk. How can I help you today?"

    def activate_call(self) -> bool:
        """Promote a pre-connected standby agent to active call mode and greet immediately."""
        was_standby = self.standby
        self.standby = False
        self.last_caller_activity_at = time.monotonic()
        self.idle_nudge_stage = 0
        self.cancel_pending_welcome()
        if not self.enable_welcome_greeting or os.getenv("RUN_LIVE_EVALS", "0") == "1":
            return False
        if self.on_hold or self.user_is_speaking or self._welcome_spoken or self.turn_id > 0:
            return False
        try:
            sess = self.session
        except Exception:
            return False
        if sess is None:
            return False
        greeting = self.welcome_greeting_phrase()
        self._welcome_spoken = True
        self._emit("call_activated", {"was_standby": was_standby, "language": self.caller_language})
        self._emit("welcome_greeting", {"message": greeting, "language": self.caller_language})
        sess.say(greeting, add_to_chat_ctx=True, allow_interruptions=True)
        return True

    def bare_greeting_reply(self, user_text: str = "") -> str:
        """Return a natural warm reply when the caller only says 'Hello' / 'Hi' / 'Heelo' / 'Hii'."""
        lower = (user_text or "").lower()
        if "नमस्कार" in (user_text or "") or "namaskar" in lower or self.caller_language == "mr":
            self.caller_language = "mr"
            if self._welcome_spoken:
                return "नमस्कार! सांगा, तुम्हाला अपॉइंटमेंट बुक करायची आहे का डॉक्टर किंवा क्लिनिकची वेळ हवी आहे?"
            return "नमस्कार, Apex Care Clinic मधून VeriDesk बोलतेय — सांगा, आज मी अपॉइंटमेंट किंवा क्लिनिकच्या माहितीबाबत कशी मदत करू?"
        if "नमस्ते" in (user_text or "") or "namaste" in lower or self.caller_language in ("hi", "hinglish"):
            if self.caller_language == "hi":
                if self._welcome_spoken:
                    return "नमस्ते! बताइए आपको अपॉइंटमेंट बुक करना है या डॉक्टरों और समय की जानकारी चाहिए?"
                return "नमस्ते, Apex Care Clinic से VeriDesk बोल रही हूँ — बताइए आपको अपॉइंटमेंट बुक करना है या क्लिनिक के बारे में जानकारी चाहिए?"
            if self.caller_language == "en":
                self.caller_language = "hinglish"
            if self._welcome_spoken:
                return "Hello! Bataiye aapko appointment book karna है ya doctors aur timings ke baare mein jaankari chahiye?"
            return "Namaste, Apex Care Clinic se VeriDesk bol rahi hoon — bataiye aapko appointment book karna है ya clinic ke baare mein jaankari chahiye?"
        if self._welcome_spoken:
            return "Hi there! Would you like to book or check an appointment, or ask about our doctors and hours?"
        return "Hi, welcome to Apex Care Clinic — this is VeriDesk. Would you like to book an appointment or ask about our doctors and timings?"

    def idle_nudge_phrase(self) -> str:
        """Return a polite 15-second inactivity prompt in caller's active language."""
        if self.caller_language == "mr":
            return "नमस्कार, आपण अजून कॉलवर आहात का? काही मदत लागल्यास सांगा."
        if self.caller_language in ("hi", "hinglish"):
            return "Hello, kya aap abhi bhi line par hain? Agar aapko kisi madad ki zaroorat ho toh bataiye."
        return "Hello, are you still there? Let me know if you need anything else."

    def idle_disconnect_phrase(self) -> str:
        """Return a courteous second-stage farewell before freeing free-tier call quota."""
        if self.caller_language == "mr":
            return "आपण सध्या व्यस्त दिसताय. गरज पडल्यास पुन्हा कधीही कॉल करू शकता—तुमचा दिवस शुभ जावो!"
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
                if self.on_hold or self._ack_spoken_this_turn or self.slow_fallback_spoken_this_turn:
                    return
                self._ack_spoken_this_turn = True
                lang = self.caller_language
                if lang == "mr":
                    if any("slot" in n for n in tool_names):
                        phrase = "एक सेकंद, उपलब्ध स्लॉट्स पाहते."
                    elif any("fact" in n for n in tool_names):
                        phrase = "एक सेकंद, क्लिनिकची माहिती पाहते."
                    elif any(k in n for n in tool_names for k in ("book", "reschedule", "cancel")):
                        phrase = "जरा थांबा, तुमची विनंती प्रक्रिया करतेय."
                    else:
                        phrase = "एक सेकंद, तपासते."
                elif lang == "hi":
                    if any("slot" in n for n in tool_names):
                        phrase = "एक सेकंड, उपलब्ध स्लॉट देख रही हूँ।"
                    elif any("fact" in n for n in tool_names):
                        phrase = "एक सेकंड, क्लिनिक की जानकारी देख रही हूँ।"
                    elif any(k in n for n in tool_names for k in ("book", "reschedule", "cancel")):
                        phrase = "बस एक सेकंड, आपकी रिक्वेस्ट प्रोसेस हो रही है।"
                    else:
                        phrase = "एक सेकंड, देख रही हूँ।"
                elif lang == "hinglish":
                    if any("slot" in n for n in tool_names):
                        phrase = "Ek second, available slots check kar rahi hoon."
                    elif any("fact" in n for n in tool_names):
                        phrase = "Ek second, clinic details check kar rahi hoon."
                    elif any(k in n for n in tool_names for k in ("book", "reschedule", "cancel")):
                        phrase = "Bas ek second, aapki request process ho rahi hai."
                    else:
                        phrase = "Ek second, check kar rahi hoon."
                else:
                    if any("slot" in n for n in tool_names):
                        phrase = "Just a sec, checking open slots."
                    elif any("fact" in n for n in tool_names):
                        phrase = "One moment, let me check clinic details."
                    elif any(k in n for n in tool_names for k in ("book", "reschedule", "cancel")):
                        phrase = "Just a moment while I confirm that for you."
                    else:
                        phrase = "Just a sec, checking that for you."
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
        if self.on_hold or self.slow_fallback_spoken_this_turn or os.getenv("RUN_LIVE_EVALS", "0") == "1":
            return False
        self.slow_fallback_spoken_this_turn = True
        self._cancel_pending_tool_ack()
        lang = self.caller_language
        if lang == "mr":
            phrase = "सिस्टिम थोडी स्लो आहे, एक सेकंद..."
        elif lang == "hi":
            phrase = "सिस्टम थोड़ा धीमा है, बस एक सेकंड..."
        elif lang == "hinglish":
            phrase = "System thoda slow hai, ek second..."
        else:
            phrase = "The system is taking a moment, let me check..."
        try:
            sess = self.session
            if sess is not None:
                sess.say(phrase, add_to_chat_ctx=False, allow_interruptions=True)
                return True
        except Exception:
            pass
        return False

    def _honest_slow_error_sentence(self) -> str:
        if self.caller_language == "mr":
            return "माफ करा, सध्या क्लिनिक सिस्टिमकडून प्रतिसाद मिळत नाहीये. कृपया थोड्या वेळाने पुन्हा प्रयत्न करा किंवा डेस्कशी जोडण्यास सांगा."
        if self.caller_language == "hi":
            return "माफ़ कीजिए, अभी क्लिनिक सिस्टम से जवाब नहीं मिल रहा है। कृपया थोड़ी देर बाद दोबारा कोशिश करें या डेस्क से जोड़ने को कहें।"
        if self.caller_language == "hinglish":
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
            slots_list = parsed.get("slots", []) if isinstance(parsed.get("slots"), list) else []
            doc_ids = {s.get("doctor_id") for s in slots_list if isinstance(s, dict) and s.get("doctor_id")}
            self._emit("state_change", {"state": "PROPOSED", "count": len(slots_list)})
            if (len(doc_ids) >= 2 or parsed.get("exact_match") is False) and self._doctor_cards_emitted_turn != self.turn_id:
                self._doctor_cards_emitted_turn = self.turn_id
                self._emit("doctor_cards", {"reason": "slot_options", "doctor_ids": sorted(doc_ids)})

        elif tool_name == "list_doctors":
            if self._doctor_cards_emitted_turn != self.turn_id:
                self._doctor_cards_emitted_turn = self.turn_id
                self._emit("doctor_cards", {"reason": "doctor_directory"})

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
        is_mr = self.caller_language == "mr"

        # 0. Guard internal credential hash leaks or unauthorized medical diagnosis/prescription claims.
        if _SECRET_LEAK_RE.search(clean):
            replacement = (
                "गोपनीयता आणि सुरक्षा नियमांमुळे मी ही अंतर्गत माहिती शेअर करू शकत नाही."
                if is_mr
                else (
                    "Privacy aur security niyamon ke karan main yeh internal jankari share nahi kar sakti."
                    if is_hi
                    else "I cannot share internal security credentials due to clinic privacy safeguards."
                )
            )
            self.blocked_unverified_count += 1
            self._emit("verification_gate", {"allowed": False, "reason": "INTERNAL_SECRET_BLOCKED"})
            return replacement, False, "INTERNAL_SECRET_BLOCKED"

        if _UNSAFE_CLINICAL_ADVICE_RE.search(clean):
            replacement = (
                "मी वैद्यकीय निदान किंवा औषधे सुचवू शकत नाही. छातीत दुखणे किंवा तातडीसाठी १०८ वर कॉल करा किंवा मी डॉक्टरांची अपॉइंटमेंट बुक करते."
                if is_mr
                else (
                    "Main medical diagnosis ya dawai nahi bata sakti. Emergency ya chest pain ke liye 108 par call karein ya doctor se appointment book karein."
                    if is_hi
                    else "I cannot provide medical diagnoses or prescriptions. For chest pain or emergencies call 108, or let me book a consultation with a doctor."
                )
            )
            self.blocked_unverified_count += 1
            self._emit("verification_gate", {"allowed": False, "reason": "CLINICAL_ADVICE_BLOCKED", "blocked_text": clean})
            return replacement, False, "CLINICAL_ADVICE_BLOCKED"

        # 1. Guard live-transfer claims when only a callback ticket exists.
        if _LIVE_TRANSFER_CLAIM_RE.search(clean) and self.turn_handoff_status != "ACCEPTED":
            replacement = (
                "आमचे क्लिनिक डेस्क ऑपरेटर सध्या उपलब्ध नाहीत, त्यामुळे मी तुमच्यासाठी कॉलबॅक तिकीट नोंदवले आहे."
                if is_mr
                else (
                    "Humare clinic desk operator abhi uplabdh nahi hain, isliye maine aapke liye callback ticket log kar diya hai."
                    if is_hi
                    else (
                        "Our clinic desk operator is currently unavailable, so I have logged a callback ticket "
                        "with your summary instead of a live transfer."
                    )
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
                    "माफ करा, तो स्लॉट जतन होण्यापूर्वीच बुक झाला. मी तुम्हाला उपलब्ध पर्यायी वेळा सांगू का?"
                    if is_mr
                    else (
                        "Maaf kijiye, woh slot save hone se pehle hi book ho gaya. Kya main aapko teen open alternative slots bataun?"
                        if is_hi
                        else (
                            "I could not confirm that booking because the slot became unavailable before it was saved. "
                            "Would you like one of the alternative open slots instead?"
                        )
                    )
                )
            elif self.turn_last_error == "TIMEOUT_UNKNOWN":
                replacement = (
                    "सिस्टम टाइमआउटमुळे अपॉइंटमेंटची पुष्टी अद्याप मिळालेली नाही; मी लगेच डेटाबेस स्थिती तपासते."
                    if is_mr
                    else (
                        "System timeout ke karan abhi booking confirm nahi hui hai, main turant transaction status check kar rahi hoon."
                        if is_hi
                        else (
                            "The clinic system timed out before returning a confirmation, so I cannot confirm the appointment yet. "
                            "Let me check the transaction status right away."
                        )
                    )
                )
            elif self.turn_last_error == "FORBIDDEN_OTHER_PATIENT":
                replacement = (
                    "गोपनीयता नियमांमुळे मी इतर रुग्णांची अपॉइंटमेंट पाहू किंवा बदलू शकत नाही."
                    if is_mr
                    else (
                        "Privacy niyamon ke karan main kisi aur patient ki appointment change nahi kar sakti."
                        if is_hi
                        else "I cannot access or modify another patient's appointment due to clinic privacy rules."
                    )
                )
            else:
                replacement = (
                    "अद्याप डेटाबेस कन्फर्मेशन पावती मिळालेली नाही. सेव्ह करण्यापूर्वी मी तुमची माहिती आणि स्पष्ट होकार तपासते."
                    if is_mr
                    else (
                        "Abhi database confirmation receipt nahi mili hai. Save karne se pehle main aapki details aur explicit haan confirm kar leti hoon."
                        if is_hi
                        else (
                            "I do not have a confirmed database receipt for that change yet. "
                            "Let me verify your details and get your explicit confirmation before saving."
                        )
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

    async def _run_delayed_welcome(self) -> None:
        """Wait for caller participant join + brief settle pause; greet unless caller spoke first."""
        try:
            if self._wait_until_caller_ready is not None:
                res = self._wait_until_caller_ready()
                if asyncio.iscoroutine(res):
                    await res

            remaining = self.greeting_delay_seconds
            while remaining > 0:
                if (
                    self.on_hold
                    or self.user_is_speaking
                    or self.agent_is_speaking
                    or self._welcome_spoken
                    or self.turn_id > 0
                ):
                    return
                step = min(0.1, remaining)
                await asyncio.sleep(step)
                remaining -= step

            if (
                self.on_hold
                or self.user_is_speaking
                or self.agent_is_speaking
                or self._welcome_spoken
                or self.turn_id > 0
            ):
                return

            try:
                sess = self.session
            except Exception:
                return
            if sess is None:
                return

            greeting = self.welcome_greeting_phrase()
            self._welcome_spoken = True
            self.last_caller_activity_at = time.monotonic()
            self.idle_nudge_stage = 0
            self._emit("welcome_greeting", {"message": greeting, "language": self.caller_language})
            sess.say(greeting, add_to_chat_ctx=True, allow_interruptions=True)
        except asyncio.CancelledError:
            return
        except Exception:
            return

    async def on_enter(self) -> None:
        if self.standby:
            return
        if not self.enable_welcome_greeting or os.getenv("RUN_LIVE_EVALS", "0") == "1":
            return
        if self._welcome_spoken or self.turn_id > 0:
            return
        self.cancel_pending_welcome()
        self._welcome_task = asyncio.create_task(self._run_delayed_welcome())

    async def on_user_turn_completed(self, turn_ctx: ChatContext, new_message: ChatMessage) -> None:
        self.reset_for_new_turn()
        user_txt = new_message.text_content or ""
        if user_txt.strip():
            prev_lang = self.caller_language
            self.caller_language = detect_language(user_txt)
            if self.caller_language != prev_lang:
                self._emit("language_detected", {"language": self.caller_language, "source": "nlu"})
        pruned = prune_chat_context(turn_ctx, self.workflow_state)
        if len(pruned.items) != len(turn_ctx.items) or pruned is not turn_ctx:
            turn_ctx.items[:] = pruned.items
            await self.update_chat_ctx(pruned, exclude_invalid_function_calls=True)

    def maybe_emit_doctor_cards_for_speech(self, text: str) -> None:
        """Emit structured doctor_cards event when assistant verbally offers doctor choices."""
        if not text or self._doctor_cards_emitted_turn == self.turn_id:
            return
        if _DOCTOR_PROMPT_RE.search(text):
            self._doctor_cards_emitted_turn = self.turn_id
            self._emit("doctor_cards", {"reason": "assistant_prompt"})

    async def _invoke_safe_mode_callback(self, reason: str) -> None:
        self.turn_handoff_status = "CALLBACK_TICKET"
        self.workflow_state["phase"] = "HANDED_OFF"
        self._emit(
            "llm_safe_mode",
            {"reason": reason[:180], "status": "CALLBACK_TICKET", "circuits": self.circuit_breaker.snapshot()},
        )
        if self._on_safe_mode_fallback is None:
            return
        try:
            res = self._on_safe_mode_fallback(reason)
            if asyncio.iscoroutine(res):
                await res
        except Exception:
            pass

    async def llm_node(
        self,
        chat_ctx: ChatContext,
        tools: list[llm.Tool],
        model_settings: ModelSettings,
    ) -> AsyncGenerator[ChatChunk | str, None]:
        """Stream tool calls with 3-tier circuit-breaker failover (Gemini -> Groq -> Safe-Mode) & Pre-TTS Gate."""
        self._sync_receipts_from_chat_ctx(chat_ctx)

        if (
            not self.turn_verified_receipts
            and not self.turn_last_error
            and _last_chat_item_is_user(chat_ctx)
        ):
            latest_user_text = next(
                (item.text_content or "" for item in reversed(chat_ctx.items) if isinstance(item, ChatMessage) and item.role == "user"),
                "",
            )
            if is_bare_greeting(latest_user_text):
                self.cancel_pending_welcome()
                reply = self.bare_greeting_reply(latest_user_text)
                self._emit(
                    "bare_greeting",
                    {"language": self.caller_language, "after_welcome": self._welcome_spoken},
                )
                yield ChatChunk(
                    id="veridesk-greeting",
                    delta=ChoiceDelta(role="assistant", content=reply),
                )
                return

        last_id = "veridesk-chunk"
        last_usage = None
        last_error_msg = "All LLM providers unavailable"

        candidates: list[tuple[str, Any | None]] = [(self.primary_llm_name, None), *self.fallback_llms]
        for idx, (provider_name, fallback_llm_inst) in enumerate(candidates):
            if self.circuit_breaker.is_open(provider_name):
                self._emit(
                    "provider_fallback",
                    {
                        "tier": "llm",
                        "provider": provider_name,
                        "skipped": True,
                        "remaining_seconds": self.circuit_breaker.remaining_seconds(provider_name),
                    },
                )
                continue

            buffer = ""
            emitted_text = False
            yielded_tool_calls = False
            next_task: asyncio.Task[Any] | None = None
            retried_timeout = False
            stream_ctx_mgr: Any = None
            has_next_candidate = any(
                not self.circuit_breaker.is_open(cname) for cname, _ in candidates[idx + 1:]
            )

            try:
                if fallback_llm_inst is None:
                    raw_stream = Agent.default.llm_node(self, chat_ctx, tools, model_settings)
                    if hasattr(raw_stream, "__await__"):
                        raw_stream = await raw_stream
                    raw_iter = raw_stream.__aiter__()
                else:
                    tool_choice = getattr(model_settings, "tool_choice", None) if model_settings else None
                    raw_stream = (
                        fallback_llm_inst.chat(chat_ctx=chat_ctx, tools=tools, tool_choice=tool_choice)
                        if tool_choice is not None
                        else fallback_llm_inst.chat(chat_ctx=chat_ctx, tools=tools)
                    )
                    if hasattr(raw_stream, "__aenter__"):
                        stream_ctx_mgr = raw_stream
                        entered = await stream_ctx_mgr.__aenter__()
                        raw_iter = entered.__aiter__()
                    else:
                        if hasattr(raw_stream, "__await__"):
                            raw_stream = await raw_stream
                        raw_iter = raw_stream.__aiter__()

                while True:
                    if next_task is None:
                        next_task = asyncio.ensure_future(raw_iter.__anext__())

                    done, _ = await asyncio.wait({next_task}, timeout=self.llm_chunk_timeout_s)
                    if next_task not in done:
                        if not retried_timeout and not has_next_candidate:
                            retried_timeout = True
                            self._emit("llm_timeout", {"retry": 1, "provider": provider_name, "timeout_s": self.llm_chunk_timeout_s})
                            self.speak_slow_fallback_once()
                            continue

                        next_task.cancel()
                        try:
                            await next_task
                        except BaseException:
                            pass
                        next_task = None
                        raise TimeoutError(f"{provider_name} timed out after {self.llm_chunk_timeout_s}s")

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
                                yielded_tool_calls = True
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

                    parts = _SENTENCE_SPLIT_RE.split(buffer)
                    if len(parts) > 1:
                        for sentence in parts[:-1]:
                            safe_sentence, allowed, _ = self.enforce_response_gate(sentence)
                            if safe_sentence:
                                emitted_text = True
                                self.maybe_emit_doctor_cards_for_speech(safe_sentence)
                                yield ChatChunk(
                                    id=last_id,
                                    delta=ChoiceDelta(role="assistant", content=safe_sentence + " "),
                                )
                            if not allowed:
                                buffer = ""
                                self.circuit_breaker.record_success(provider_name)
                                return
                        buffer = parts[-1]
                    elif len(buffer) >= 72:
                        clause_parts = _CLAUSE_FLUSH_RE.split(buffer)
                        if len(clause_parts) > 1 and not re.search(r"\b(?:Dr|Mr|Ms|Mrs|Rs)\.$", clause_parts[0].strip(), re.I):
                            first_clause = clause_parts[0].strip()
                            if len(first_clause) >= 30 and not _MUTATION_CLAIM_RE.search(first_clause):
                                safe_clause, allowed, _ = self.enforce_response_gate(first_clause)
                                if safe_clause and allowed:
                                    emitted_text = True
                                    self.maybe_emit_doctor_cards_for_speech(safe_clause)
                                    yield ChatChunk(
                                        id=last_id,
                                        delta=ChoiceDelta(role="assistant", content=safe_clause + " "),
                                    )
                                    buffer = " ".join(clause_parts[1:])

                if buffer.strip() or last_usage is not None:
                    safe_tail, _, _ = self.enforce_response_gate(buffer)
                    if safe_tail:
                        self.maybe_emit_doctor_cards_for_speech(safe_tail)
                    yield ChatChunk(
                        id=last_id,
                        delta=ChoiceDelta(role="assistant", content=safe_tail) if safe_tail else None,
                        usage=last_usage,
                    )
                self.circuit_breaker.record_success(provider_name)
                return

            except Exception as exc:
                self._cancel_pending_tool_ack()
                if next_task is not None and not next_task.done():
                    next_task.cancel()
                    try:
                        await next_task
                    except BaseException:
                        pass
                last_error_msg = f"{provider_name}: {str(exc)[:140]}"
                self.circuit_breaker.record_failure(provider_name, error=exc, open_immediately=True)
                self._emit("llm_error", {"provider": provider_name, "error": str(exc)[:180]})
                next_provider = next(
                    (cname for cname, _ in candidates[idx + 1:] if not self.circuit_breaker.is_open(cname)),
                    "safe_mode",
                )
                self._emit(
                    "provider_fallback",
                    {"tier": "llm", "from": provider_name, "to": next_provider, "reason": str(exc)[:140]},
                )
                if emitted_text or yielded_tool_calls:
                    yield ChatChunk(
                        id=last_id,
                        delta=ChoiceDelta(role="assistant", content=self._honest_slow_error_sentence()),
                        usage=last_usage,
                    )
                    return
                continue
            finally:
                if stream_ctx_mgr is not None:
                    try:
                        await stream_ctx_mgr.__aexit__(None, None, None)
                    except Exception:
                        pass

        # Tier 3 Deterministic Safe-Mode (0 tokens): insert callback ticket & speak pre-built humanized line.
        safe_lang = self.caller_language
        latest_user_fallback = next(
            (
                item.text_content or ""
                for item in reversed(chat_ctx.items)
                if isinstance(item, ChatMessage) and item.role == "user"
            ),
            "",
        )
        if latest_user_fallback.strip():
            inferred_lang = detect_language(latest_user_fallback)
            if inferred_lang != "en" or safe_lang == "en":
                safe_lang = inferred_lang
        await self._invoke_safe_mode_callback(last_error_msg)
        yield ChatChunk(
            id=last_id,
            delta=ChoiceDelta(role="assistant", content=get_safe_mode_callback_speech(safe_lang)),
            usage=last_usage,
        )

    async def tts_node(
        self,
        text: AsyncIterable[str],
        model_settings: ModelSettings,
    ) -> AsyncGenerator[Any, None]:
        """Smooth 50ms frame delivery with a 280ms jitter pre-buffer and clean hold suppression."""
        if self.on_hold:
            async for _chunk in text:
                if not self.on_hold:
                    break
            return

        async def _normalized_tts_text() -> AsyncGenerator[str, None]:
            # Normalize abbreviations, currency markers, parentheses, Apex, and clean Devanagari है across chunk boundaries.
            tts_model = ""
            try:
                sess_tts = getattr(self.session, "tts", None)
                models = [getattr(sess_tts, "model", None)]
                models.extend(getattr(sub, "model", None) for sub in (getattr(sess_tts, "_tts", None) or []))
                tts_model = " ".join(str(m or "") for m in models).lower()
            except Exception:
                tts_model = ""
            pending = ""
            incomplete_re = re.compile(r"(?:\bDr|\bRs|\bM\.?D?)$", re.IGNORECASE)
            async for chunk in text:
                if self.on_hold:
                    return
                if not chunk:
                    continue
                pending += chunk
                if incomplete_re.search(pending.rstrip()):
                    continue
                normalized = normalize_text_for_speech(
                    pending,
                    caller_language=self.caller_language,
                    tts_model=tts_model,
                )
                pending = ""
                if normalized:
                    yield normalized
            if pending and not self.on_hold:
                normalized = normalize_text_for_speech(
                    pending,
                    caller_language=self.caller_language,
                    tts_model=tts_model,
                )
                if normalized:
                    yield normalized

        raw_frames = Agent.default.tts_node(self, _normalized_tts_text(), model_settings)
        if asyncio.iscoroutine(raw_frames):
            raw_frames = await raw_frames
        if raw_frames is None:
            return
        async for frame in smooth_tts_frame_stream(
            raw_frames,
            is_held=lambda: self.on_hold,
        ):
            if self.on_hold:
                return
            yield frame
