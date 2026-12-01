"""Provider factory — resolves configured provider implementations from Settings."""

from __future__ import annotations

from dani_voice.config import Settings
from dani_voice.providers.base import LLMProvider
from dani_voice.providers.llm.gemini import GeminiLLMProvider
from dani_voice.providers.llm.mock import MockLLMProvider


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


def build_llm_provider(settings: Settings, *, force_mock: bool = False) -> LLMProvider:
    """Instantiate the configured `LLMProvider` without coupling callers to vendor SDKs."""
    if force_mock or settings.llm_provider == "mock":
        return MockLLMProvider()
    if settings.llm_provider == "gemini":
        return GeminiLLMProvider(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
        )
    raise NotImplementedError(
        f"LLM provider '{settings.llm_provider}' adapter is not implemented yet."
    )
