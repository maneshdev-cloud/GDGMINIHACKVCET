"""Swappable BYOK provider factory (never uses LiveKit Inference STT/LLM/TTS gateway)."""

from __future__ import annotations

import logging
import os
from typing import Any

from dotenv import load_dotenv
from livekit.agents import inference, llm, stt, tts, vad
from livekit.plugins import deepgram, google, sarvam, silero

load_dotenv()

logger = logging.getLogger("veridesk.providers")

_PLACEHOLDER_PREFIXES = ("your_", "replace_", "example_")


def has_real_key(env_name: str) -> bool:
    """Return True if env_name is set to a non-placeholder credential."""
    val = os.getenv(env_name, "").strip()
    if not val:
        return False
    lower = val.lower()
    if any(lower.startswith(p) for p in _PLACEHOLDER_PREFIXES) or "your-project" in lower:
        return False
    return True


def is_sarvam_configured() -> bool:
    """Return True when optional SARVAM_API_KEY is configured with a non-placeholder value."""
    return has_real_key("SARVAM_API_KEY")


def get_provider_names() -> tuple[str, str]:
    speech = os.getenv("SPEECH_PROVIDER", "deepgram").strip().lower()
    llm_name = os.getenv("LLM_PROVIDER", "google").strip().lower()
    return speech, llm_name


def resolve_effective_providers(
    speech_provider: str | None = None,
    llm_provider: str | None = None,
) -> tuple[str, str]:
    """Resolve active speech & LLM providers, falling back gracefully if optional Sarvam key is absent."""
    speech = (speech_provider or os.getenv("SPEECH_PROVIDER", "deepgram")).strip().lower()
    llm_name = (llm_provider or os.getenv("LLM_PROVIDER", "google")).strip().lower()

    if speech == "sarvam" and not is_sarvam_configured():
        logger.warning("SPEECH_PROVIDER=sarvam requested but SARVAM_API_KEY is absent; falling back to deepgram.")
        speech = "deepgram"
    elif speech not in ("deepgram", "sarvam"):
        logger.warning("Unknown SPEECH_PROVIDER=%r; falling back to deepgram.", speech)
        speech = "deepgram"

    if llm_name == "sarvam" and not is_sarvam_configured():
        logger.warning("LLM_PROVIDER=sarvam requested but SARVAM_API_KEY is absent; falling back to google.")
        llm_name = "google"
    elif llm_name not in ("google", "sarvam"):
        logger.warning("Unknown LLM_PROVIDER=%r; falling back to google.", llm_name)
        llm_name = "google"

    return speech, llm_name


def get_provider_status() -> dict[str, Any]:
    """Return non-secret readiness flags and effective providers for health/overview endpoints."""
    eff_speech, eff_llm = resolve_effective_providers()
    lk_url = os.getenv("LIVEKIT_URL", "").strip()
    lk_ready = (
        lk_url.startswith(("ws://", "wss://"))
        and "your-project" not in lk_url.lower()
        and has_real_key("LIVEKIT_API_KEY")
        and has_real_key("LIVEKIT_API_SECRET")
    )
    return {
        "speech_provider": eff_speech,
        "llm_provider": eff_llm,
        "livekit_configured": lk_ready,
        "deepgram_configured": has_real_key("DEEPGRAM_API_KEY"),
        "google_configured": has_real_key("GOOGLE_API_KEY"),
        "sarvam_configured": is_sarvam_configured(),
    }


def build_stt(speech_provider: str | None = None) -> stt.STT:
    """Instantiate streaming STT via direct BYOK plugin."""
    provider, _ = resolve_effective_providers(speech_provider=speech_provider)
    if provider == "sarvam":
        return sarvam.STTRealtime(
            model=os.getenv("SARVAM_STT_MODEL", "saaras:v4"),
            language="auto",
            mode="codemix",
            stream_type="fast",
        )
    return deepgram.STT(
        model=os.getenv("DEEPGRAM_STT_MODEL", "nova-3"),
        language="multi",
        smart_format=True,
        interim_results=True,
        endpointing_ms=250,
    )


def build_tts(speech_provider: str | None = None) -> tts.TTS:
    """Instantiate low-latency streaming TTS via direct BYOK plugin."""
    provider, _ = resolve_effective_providers(speech_provider=speech_provider)
    if provider == "sarvam":
        return sarvam.TTS(
            model=os.getenv("SARVAM_TTS_MODEL", "bulbul:v4-flash"),
            target_language_code="en-IN",
            speaker=os.getenv("SARVAM_TTS_SPEAKER", "simran_enhi_customer"),
        )
    return deepgram.TTS(
        model=os.getenv("DEEPGRAM_TTS_MODEL", "aura-2-andromeda-en"),
    )


def build_llm(llm_provider: str | None = None) -> llm.LLM:
    """Instantiate fast tool-calling LLM via direct BYOK plugin."""
    _, provider = resolve_effective_providers(llm_provider=llm_provider)
    if provider == "sarvam":
        return sarvam.LLM(
            model=os.getenv("SARVAM_LLM_MODEL", "sarvam-105b-conversations"),
            temperature=0.2,
        )
    return google.LLM(
        model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite"),
        temperature=0.2,
    )


def build_vad_and_turn_handling(speech_provider: str | None = None) -> tuple[vad.VAD | None, dict[str, Any]]:
    """Build local VAD + CPU turn detector + backchannel-safe interruption configuration."""
    provider, _ = resolve_effective_providers(speech_provider=speech_provider)
    if provider == "sarvam":
        # Sarvam STTRealtime performs server-side VAD.
        return None, {
            "turn_detection": "stt",
            "endpointing": {"mode": "fixed", "min_delay": 0.2, "max_delay": 2.5},
            "preemptive_generation": {"enabled": False},
            "interruption": {
                "enabled": True,
                "min_duration": 0.5,
                "min_words": 2,
                "resume_false_interruption": True,
            },
        }

    return silero.VAD.load(), {
        "turn_detection": inference.TurnDetector(version="v1-mini", local_fallback=True),
        "endpointing": {"mode": "fixed", "min_delay": 0.35, "max_delay": 2.5},
        "preemptive_generation": {"enabled": False},
        "interruption": {
            "enabled": True,
            "min_duration": 0.5,
            "min_words": 2,
            "resume_false_interruption": True,
        },
    }
