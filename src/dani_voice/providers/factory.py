"""Provider factory scaffold — resolves provider implementations from Settings."""

from __future__ import annotations

from dani_voice.config import Settings


def describe_configured_providers(settings: Settings) -> dict[str, str]:
    """Return a summary mapping of each provider slot to its configured backend name."""
    return {
        "llm": settings.llm_provider,
        "stt": settings.stt_provider,
        "tts": settings.tts_provider,
        "lead_store": settings.lead_store_provider,
        "notifier": settings.notifier_provider,
        "telephony": settings.telephony_provider,
    }
