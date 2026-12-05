"""Swappable BYOK provider factory (never uses LiveKit Inference STT/LLM/TTS gateway)."""

from __future__ import annotations

import inspect
import logging
import os
from typing import Any

from dotenv import load_dotenv
from livekit.agents import inference, llm, stt, tts, vad
from livekit.plugins import deepgram, google, openai, sarvam, silero

from agent.fallbacks import ProviderCircuitBreaker, resolve_llm_chain, resolve_stt_chain, resolve_tts_chain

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


def is_groq_configured() -> bool:
    """Return True when GROQ_API_KEY is configured with a non-placeholder value."""
    return has_real_key("GROQ_API_KEY")


def get_locked_sarvam_speaker() -> str:
    """Return the single locked Sarvam Bulbul speaker voice shared across all languages."""
    return os.getenv("SARVAM_TTS_SPEAKER", "simran_enhi_customer").strip() or "simran_enhi_customer"


def get_provider_names() -> tuple[str, str]:
    speech = os.getenv("SPEECH_PROVIDER", "sarvam").strip().lower()
    llm_name = os.getenv("LLM_PROVIDER", "google").strip().lower()
    return speech, llm_name


def resolve_effective_providers(
    speech_provider: str | None = None,
    llm_provider: str | None = None,
) -> tuple[str, str]:
    """Resolve active speech & LLM providers, defaulting to Sarvam speech with clean fallbacks."""
    speech = (speech_provider or os.getenv("SPEECH_PROVIDER", "sarvam")).strip().lower()
    llm_name = (llm_provider or os.getenv("LLM_PROVIDER", "google")).strip().lower()

    if speech == "sarvam" and not is_sarvam_configured():
        logger.warning("SPEECH_PROVIDER=sarvam requested but SARVAM_API_KEY is absent; falling back to deepgram.")
        speech = "deepgram"
    elif speech not in ("deepgram", "sarvam"):
        logger.warning("Unknown SPEECH_PROVIDER=%r; falling back to deepgram.", speech)
        speech = "deepgram"

    if llm_name == "groq" and not is_groq_configured():
        logger.warning("LLM_PROVIDER=groq requested but GROQ_API_KEY is absent; falling back to google.")
        llm_name = "google"
    elif llm_name == "sarvam" and not is_sarvam_configured():
        logger.warning("LLM_PROVIDER=sarvam requested but SARVAM_API_KEY is absent; falling back to google.")
        llm_name = "google"
    elif llm_name not in ("google", "groq", "sarvam"):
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
        "groq_configured": is_groq_configured(),
        "sarvam_configured": is_sarvam_configured(),
        "sarvam_speaker": get_locked_sarvam_speaker(),
    }


def load_fast_vad() -> vad.VAD:
    """Load Silero VAD with snappy silence thresholds tuned for low first-audio latency."""
    return silero.VAD.load(
        min_speech_duration=0.05,
        min_silence_duration=0.35,
        prefix_padding_duration=0.3,
        activation_threshold=0.5,
    )


def build_stt(speech_provider: str | None = None) -> stt.STT:
    """Instantiate streaming STT via direct BYOK plugin."""
    provider, _ = resolve_effective_providers(speech_provider=speech_provider)
    if provider == "sarvam":
        return sarvam.STTRealtime(
            model=os.getenv("SARVAM_STT_MODEL", "saaras:v4"),
            language="auto",
            mode="codemix",
            stream_type="fast",
            vad_min_silence_ms=300,
        )
    stt_kwargs: dict[str, Any] = {
        "model": os.getenv("DEEPGRAM_STT_MODEL", "nova-3"),
        "language": "multi",
        "smart_format": True,
        "interim_results": True,
        "no_delay": True,
        "vad_events": True,
        "endpointing_ms": 150,
    }
    try:
        stt_params = inspect.signature(deepgram.STT.__init__).parameters
        if "language_hint" in stt_params:
            stt_kwargs["language_hint"] = ["en", "hi", "mr"]
    except (TypeError, ValueError):
        pass
    try:
        return deepgram.STT(**stt_kwargs)
    except TypeError:
        stt_kwargs.pop("language_hint", None)
        return deepgram.STT(**stt_kwargs)


def resolve_deepgram_tts_model(language: str = "en") -> str:
    """Resolve Deepgram Flux TTSv2 model with Marathi override fallback to flux-anjali-hi."""
    configured = os.getenv("DEEPGRAM_TTS_MODEL", "").strip()
    primary_flux = configured if configured.startswith("flux-") else "flux-anjali-hi"
    if (language or "").strip().lower() == "mr":
        marathi_model = os.getenv("DEEPGRAM_MARATHI_TTS_MODEL", "").strip()
        if marathi_model:
            return marathi_model
        return primary_flux
    return primary_flux


def build_tts(speech_provider: str | None = None, *, language: str = "en") -> tts.TTS:
    """Instantiate low-latency streaming TTS (Sarvam Bulbul primary, Deepgram Flux TTSv2 fallback -> aura-2)."""
    provider, _ = resolve_effective_providers(speech_provider=speech_provider)
    if provider == "sarvam":
        return sarvam.TTS(
            model=os.getenv("SARVAM_TTS_MODEL", "bulbul:v4-flash"),
            target_language_code="en-IN",
            speaker=get_locked_sarvam_speaker(),
            speech_sample_rate=22050,
            min_buffer_size=35,
            max_chunk_length=120,
            pace=1.02,
        )
    tts_v2_cls = getattr(deepgram, "TTSv2", None)
    if tts_v2_cls is not None:
        try:
            return tts_v2_cls(
                model=resolve_deepgram_tts_model(language),
                encoding="linear16",
                sample_rate=24000,
            )
        except Exception as exc:
            logger.warning("Deepgram TTSv2 unavailable or failed (%s); falling back to aura-2.", exc)
    else:
        logger.warning("Deepgram TTSv2 class unavailable in plugin; falling back cleanly to aura-2.")

    configured = os.getenv("DEEPGRAM_TTS_MODEL", "").strip()
    aura_fallback = configured if configured.startswith("aura-") else "aura-2-andromeda-en"
    return deepgram.TTS(
        model=aura_fallback,
        encoding="linear16",
        sample_rate=24000,
    )


def build_groq_llm(model_name: str | None = None) -> llm.LLM:
    """Instantiate Groq OpenAI-compatible LLM using GROQ_API_KEY from environment."""
    return openai.LLM(
        model=model_name or os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
        base_url="https://api.groq.com/openai/v1",
        api_key=os.getenv("GROQ_API_KEY", "").strip() or "groq-unconfigured",
        temperature=0.2,
    )


def build_llm(llm_provider: str | None = None) -> llm.LLM:
    """Instantiate fast tool-calling LLM via direct BYOK plugin with zero thinking-token delay."""
    _, provider = resolve_effective_providers(llm_provider=llm_provider)
    if provider == "sarvam":
        return sarvam.LLM(
            model=os.getenv("SARVAM_LLM_MODEL", "sarvam-105b-conversations"),
            temperature=0.2,
        )
    if provider == "groq":
        return build_groq_llm()
    return google.LLM(
        model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite"),
        temperature=0.2,
        thinking_config={"thinking_budget": 0},
    )


def build_resilient_stt(
    breaker: ProviderCircuitBreaker,
    *,
    speech_provider: str | None = None,
    prewarmed_vad: vad.VAD | None = None,
) -> stt.STT:
    """Build Sarvam Saaras primary STT with Deepgram nova-3 (multi) circuit-breaker fallback."""
    eff_speech, _ = resolve_effective_providers(speech_provider=speech_provider)
    sarvam_ready = eff_speech == "sarvam" and is_sarvam_configured()
    deepgram_ready = has_real_key("DEEPGRAM_API_KEY")
    chain = resolve_stt_chain(breaker, sarvam_ready=sarvam_ready, deepgram_ready=deepgram_ready)
    if not chain:
        chain = ["sarvam_stt" if sarvam_ready else "deepgram_stt"]
    instances = [
        build_stt("sarvam") if name == "sarvam_stt" else build_stt("deepgram")
        for name in chain
    ]
    if len(instances) == 1:
        return instances[0]
    return stt.FallbackAdapter(
        instances,
        vad=prewarmed_vad,
        attempt_timeout=8.0,
        max_retry_per_stt=0,
        retry_interval=breaker.cooldown_seconds,
    )


def build_resilient_tts(
    breaker: ProviderCircuitBreaker,
    *,
    speech_provider: str | None = None,
) -> tts.TTS:
    """Build Sarvam Bulbul primary TTS (single locked speaker) with Deepgram TTSv2 flux-anjali-hi fallback."""
    eff_speech, _ = resolve_effective_providers(speech_provider=speech_provider)
    sarvam_ready = eff_speech == "sarvam" and is_sarvam_configured()
    deepgram_ready = has_real_key("DEEPGRAM_API_KEY")
    chain = resolve_tts_chain(breaker, sarvam_ready=sarvam_ready, deepgram_ready=deepgram_ready)
    if not chain:
        chain = ["sarvam_tts" if sarvam_ready else "deepgram_tts"]
    instances = [
        build_tts("sarvam") if name == "sarvam_tts" else build_tts("deepgram")
        for name in chain
    ]
    if len(instances) == 1:
        return instances[0]
    return tts.FallbackAdapter(instances, max_retry_per_tts=0)


def build_llm_chain(
    breaker: ProviderCircuitBreaker,
    *,
    llm_provider: str | None = None,
) -> tuple[str, llm.LLM, list[tuple[str, llm.LLM]]]:
    """Build primary LLM + Groq fallback chain obeying circuit-breaker state."""
    _, eff_llm = resolve_effective_providers(llm_provider=llm_provider)
    gemini_ready = eff_llm == "google" or has_real_key("GOOGLE_API_KEY")
    groq_ready = is_groq_configured()
    ordered = resolve_llm_chain(breaker, gemini_ready=gemini_ready, groq_ready=groq_ready)
    if eff_llm == "groq" and groq_ready and "groq" in ordered:
        ordered = ["groq", *[x for x in ordered if x != "groq"]]
    if not ordered:
        ordered = ["gemini"]
    primary_name = ordered[0]
    primary_llm = build_llm("google" if primary_name == "gemini" else primary_name)
    fallbacks: list[tuple[str, llm.LLM]] = [
        (name, build_groq_llm() if name == "groq" else build_llm("google"))
        for name in ordered[1:]
    ]
    return primary_name, primary_llm, fallbacks


def is_preemptive_generation_enabled() -> bool:
    """Return True when PREEMPTIVE_GENERATION is enabled (defaults to False to conserve Gemini RPD)."""
    return os.getenv("PREEMPTIVE_GENERATION", "false").strip().lower() in ("1", "true", "yes", "on")


def build_vad_and_turn_handling(
    speech_provider: str | None = None,
    prewarmed_vad: vad.VAD | None = None,
) -> tuple[vad.VAD | None, dict[str, Any]]:
    """Build local VAD + CPU turn detector + preemptive generation + backchannel-safe interruptions."""
    provider, _ = resolve_effective_providers(speech_provider=speech_provider)
    preemptive_cfg = {
        "enabled": is_preemptive_generation_enabled(),
        "preemptive_tts": False,
        "max_speech_duration": 10.0,
        "max_retries": 2,
    }
    interruption_cfg = {
        "enabled": True,
        "min_duration": 0.5,
        "min_words": 2,
        "resume_false_interruption": True,
    }
    if provider == "sarvam":
        # Sarvam STTRealtime performs server-side VAD.
        return None, {
            "turn_detection": "stt",
            "endpointing": {"mode": "fixed", "min_delay": 0.2, "max_delay": 2.0},
            "preemptive_generation": preemptive_cfg,
            "interruption": interruption_cfg,
        }

    return (prewarmed_vad if prewarmed_vad is not None else load_fast_vad()), {
        "turn_detection": inference.TurnDetector(version="v1-mini", local_fallback=True),
        "endpointing": {"mode": "fixed", "min_delay": 0.25, "max_delay": 2.2},
        "preemptive_generation": preemptive_cfg,
        "interruption": interruption_cfg,
    }
