"""Lightweight 3-tier circuit breaker and zero-token Safe-Mode fallback helpers."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

DEFAULT_CIRCUIT_OPEN_SECONDS = 60.0

SAFE_MODE_CALLBACK_SPEECH = (
    "Maaf kijiye, abhi clinic ka system thoda busy chal raha hai. "
    "Maine aapki priority callback request doctor ke desk par bhej di hai — aapko jaldi call back aa jayega."
)

_SAFE_MODE_SPEECH_BY_LANG: dict[str, str] = {
    "en": (
        "I'm really sorry, our clinic desk system is briefly busy right now. "
        "I've sent your priority callback request straight to the desk, and someone will call you back shortly."
    ),
    "hi": (
        "माफ़ कीजिए, अभी क्लिनिक का सिस्टम थोड़ा व्यस्त है। "
        "मैंने आपकी प्रायोरिटी कॉलबैक रिक्वेस्ट डॉक्टर के डेस्क पर भेज दी है — आपको जल्दी ही कॉल आ जाएगा।"
    ),
    "hinglish": SAFE_MODE_CALLBACK_SPEECH,
    "mr": (
        "माफ करा, सध्या क्लिनिकची सिस्टिम थोडी व्यस्त आहे. "
        "मी तुमची प्रायोरिटी कॉलबॅक विनंती डॉक्टरांच्या डेस्ककडे पाठवली आहे — तुम्हाला लवकरच कॉल येईल."
    ),
}


def get_safe_mode_callback_speech(language: str = "en") -> str:
    """Return a natural, native Tier-3 Safe-Mode callback line matched to caller language."""
    norm = (language or "en").strip().lower()
    if norm.startswith("mr"):
        return _SAFE_MODE_SPEECH_BY_LANG["mr"]
    if norm == "hi":
        return _SAFE_MODE_SPEECH_BY_LANG["hi"]
    if norm.startswith("hi") or norm == "hinglish":
        return _SAFE_MODE_SPEECH_BY_LANG["hinglish"]
    return _SAFE_MODE_SPEECH_BY_LANG["en"]


def extract_status_code(error: str | Exception | None) -> int | None:
    """Extract numeric HTTP status code from provider exception or error string if available."""
    if error is None or isinstance(error, str):
        return None
    for attr in ("status_code", "code", "status"):
        val = getattr(error, attr, None)
        if isinstance(val, int) and 100 <= val <= 599:
            return val
    return None


def is_transient_provider_error(
    *,
    status_code: int | None = None,
    error: str | Exception | None = None,
) -> bool:
    """Return True for HTTP 429, 5xx, timeout, rate-limit, or connection failures."""
    code = status_code if status_code is not None else extract_status_code(error)
    if code is not None and (code == 429 or 500 <= code <= 599):
        return True
    if isinstance(error, TimeoutError):
        return True
    type_name = type(error).__name__.lower() if error is not None else ""
    if any(k in type_name for k in ("timeout", "connection", "apistatus", "ratelimit")):
        return True
    msg = str(error or "").lower()
    if any(
        tok in msg
        for tok in (
            "429",
            "500",
            "502",
            "503",
            "504",
            "rate limit",
            "rate_limit",
            "quota",
            "resource_exhausted",
            "timeout",
            "timed out",
            "temporarily unavailable",
            "service unavailable",
            "connection",
        )
    ):
        return True
    return False


@dataclass
class _CircuitEntry:
    failures: int = 0
    open_until: float = 0.0
    last_error: str = ""
    last_status_code: int | None = None


class ProviderCircuitBreaker:
    """Thread-safe per-provider circuit breaker opening for 60s on 429/5xx/timeouts."""

    def __init__(
        self,
        *,
        cooldown_seconds: float = DEFAULT_CIRCUIT_OPEN_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.cooldown_seconds = max(0.01, float(cooldown_seconds))
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._entries: dict[str, _CircuitEntry] = {}

    def is_open(self, provider: str) -> bool:
        now = self._clock()
        with self._lock:
            entry = self._entries.get(provider)
            if entry is None or entry.open_until <= 0.0:
                return False
            if now >= entry.open_until:
                # Half-open recovery once cooldown expires cleanly.
                entry.open_until = 0.0
                return False
            return True

    def remaining_seconds(self, provider: str) -> float:
        now = self._clock()
        with self._lock:
            entry = self._entries.get(provider)
            if entry is None or entry.open_until <= now:
                return 0.0
            return round(entry.open_until - now, 2)

    def record_failure(
        self,
        provider: str,
        *,
        status_code: int | None = None,
        error: str | Exception | None = None,
        open_immediately: bool | None = None,
    ) -> bool:
        """Record a provider failure and open its circuit for cooldown_seconds on transient faults."""
        now = self._clock()
        code = status_code if status_code is not None else extract_status_code(error)
        transient = is_transient_provider_error(status_code=code, error=error)
        should_open = transient if open_immediately is None else bool(open_immediately)

        with self._lock:
            entry = self._entries.setdefault(provider, _CircuitEntry())
            entry.failures += 1
            entry.last_error = str(error or "")[:180]
            entry.last_status_code = code
            if should_open or transient or entry.failures >= 2:
                entry.open_until = now + self.cooldown_seconds
                return True
            return False

    def record_success(self, provider: str) -> None:
        with self._lock:
            entry = self._entries.get(provider)
            if entry is not None:
                entry.failures = 0
                entry.open_until = 0.0
                entry.last_error = ""
                entry.last_status_code = None

    def select_provider(self, candidates: list[str]) -> str | None:
        """Return first provider in priority order whose circuit is currently closed."""
        for name in candidates:
            if name and not self.is_open(name):
                return name
        return None

    def snapshot(self) -> dict[str, dict[str, Any]]:
        now = self._clock()
        with self._lock:
            out: dict[str, dict[str, Any]] = {}
            for name, entry in self._entries.items():
                is_open = entry.open_until > now
                out[name] = {
                    "open": is_open,
                    "remaining_seconds": round(max(0.0, entry.open_until - now), 2),
                    "failures": entry.failures,
                    "last_status_code": entry.last_status_code,
                    "last_error": entry.last_error,
                }
            return out


def resolve_stt_chain(
    breaker: ProviderCircuitBreaker,
    *,
    sarvam_ready: bool,
    deepgram_ready: bool,
) -> list[str]:
    """Order STT providers with Sarvam Saaras primary and Deepgram nova-3 fallback."""
    candidates: list[str] = []
    if sarvam_ready:
        candidates.append("sarvam_stt")
    if deepgram_ready:
        candidates.append("deepgram_stt")
    return [name for name in candidates if not breaker.is_open(name)]


def resolve_tts_chain(
    breaker: ProviderCircuitBreaker,
    *,
    sarvam_ready: bool,
    deepgram_ready: bool,
) -> list[str]:
    """Order TTS providers with Sarvam Bulbul primary and Deepgram TTSv2 flux-anjali-hi (aura-2 fallback)."""
    candidates: list[str] = []
    if sarvam_ready:
        candidates.append("sarvam_tts")
    if deepgram_ready:
        candidates.append("deepgram_tts")
    return [name for name in candidates if not breaker.is_open(name)]


def resolve_llm_chain(
    breaker: ProviderCircuitBreaker,
    *,
    gemini_ready: bool,
    groq_ready: bool,
) -> list[str]:
    """Order LLM providers: Google Gemini primary -> Groq fallback -> empty (Tier 3 Safe-Mode)."""
    candidates: list[str] = []
    if gemini_ready:
        candidates.append("gemini")
    if groq_ready:
        candidates.append("groq")
    return [name for name in candidates if not breaker.is_open(name)]
