"""Provider factory resolving LLM, STT, and TTS adapters with optional mid-call fallback."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Literal

from dani_voice.config import Settings
from dani_voice.providers.base import (
    LLMProvider,
    STTProvider,
    STTResult,
    TTSProvider,
    TTSResult,
)
from dani_voice.providers.llm.gemini import GeminiLLMProvider
from dani_voice.providers.llm.mock import MockLLMProvider
from dani_voice.providers.stt.google import GoogleSTTProvider
from dani_voice.providers.stt.mock import MockSTTProvider
from dani_voice.providers.stt.nvidia_nim import NvidiaNimSTTProvider
from dani_voice.providers.stt.sarvam import SarvamSTTProvider
from dani_voice.providers.tts.google import GoogleTTSProvider
from dani_voice.providers.tts.mock import MockTTSProvider
from dani_voice.providers.tts.nvidia_nim import NvidiaNimTTSProvider
from dani_voice.providers.tts.sarvam import SarvamTTSProvider
from dani_voice.utils.logger import get_logger

logger = get_logger("dani_voice.factory")


class FallbackSTTProvider(STTProvider):
    """Wraps a primary `STTProvider` and fails over transparently if it errors mid-call."""

    def __init__(self, primary: STTProvider, fallback: STTProvider | None = None) -> None:
        self._primary = primary
        self._fallback = fallback
        self.provider_name = primary.provider_name

    async def transcribe(
        self,
        audio_bytes: bytes,
        sample_rate: int = 8000,
        language_hints: list[str] | None = None,
    ) -> STTResult:
        try:
            return await self._primary.transcribe(
                audio_bytes=audio_bytes,
                sample_rate=sample_rate,
                language_hints=language_hints,
            )
        except Exception as primary_exc:
            if self._fallback is None:
                raise
            logger.warning(
                "Primary STT '%s' failed (%s); switching to fallback '%s'.",
                self._primary.provider_name,
                primary_exc,
                self._fallback.provider_name,
            )
            self.provider_name = self._fallback.provider_name
            return await self._fallback.transcribe(
                audio_bytes=audio_bytes,
                sample_rate=sample_rate,
                language_hints=language_hints,
            )

    async def health_check(self) -> tuple[bool, str]:
        return await self._primary.health_check()


class FallbackTTSProvider(TTSProvider):
    """Wraps a primary `TTSProvider` and fails over transparently if it errors mid-call."""

    def __init__(self, primary: TTSProvider, fallback: TTSProvider | None = None) -> None:
        self._primary = primary
        self._fallback = fallback
        self.provider_name = primary.provider_name

    async def synthesize(
        self,
        text: str,
        language: Literal["hi", "en", "hinglish"] = "hinglish",
        voice_id: str | None = None,
        sample_rate: int = 8000,
    ) -> TTSResult:
        try:
            return await self._primary.synthesize(
                text=text,
                language=language,
                voice_id=voice_id,
                sample_rate=sample_rate,
            )
        except Exception as primary_exc:
            if self._fallback is None:
                raise
            logger.warning(
                "Primary TTS '%s' failed (%s); switching to fallback '%s'.",
                self._primary.provider_name,
                primary_exc,
                self._fallback.provider_name,
            )
            self.provider_name = self._fallback.provider_name
            return await self._fallback.synthesize(
                text=text,
                language=language,
                voice_id=None,
                sample_rate=sample_rate,
            )

    async def stream_synthesize(
        self,
        text: str,
        language: Literal["hi", "en", "hinglish"] = "hinglish",
        voice_id: str | None = None,
        sample_rate: int = 8000,
    ) -> AsyncIterator[TTSResult]:
        yielded = False
        try:
            async for chunk in self._primary.stream_synthesize(
                text=text,
                language=language,
                voice_id=voice_id,
                sample_rate=sample_rate,
            ):
                yielded = True
                yield chunk
        except Exception as primary_exc:
            if yielded or self._fallback is None:
                raise
            logger.warning(
                "Primary TTS stream '%s' failed (%s); switching to fallback '%s'.",
                self._primary.provider_name,
                primary_exc,
                self._fallback.provider_name,
            )
            self.provider_name = self._fallback.provider_name
            async for chunk in self._fallback.stream_synthesize(
                text=text,
                language=language,
                voice_id=None,
                sample_rate=sample_rate,
            ):
                yield chunk

    async def health_check(self) -> tuple[bool, str]:
        return await self._primary.health_check()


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


def _instantiate_stt(name: str, settings: Settings) -> STTProvider | None:
    if name == "mock":
        return MockSTTProvider()
    if name == "sarvam" and settings.sarvam_api_key.strip():
        return SarvamSTTProvider(
            api_key=settings.sarvam_api_key,
            model=settings.sarvam_stt_model,
            mode=settings.sarvam_stt_mode,
        )
    if name == "google":
        sa_path = settings.google_service_account_json_path.strip()
        if sa_path and Path(sa_path).is_file():
            return GoogleSTTProvider(service_account_json_path=sa_path)
        return None
    if name == "nvidia_nim" and settings.nvidia_api_key.strip():
        return NvidiaNimSTTProvider(
            api_key=settings.nvidia_api_key,
            endpoint_url=settings.nvidia_asr_url,
            function_id=settings.nvidia_asr_function_id,
        )
    return None


def _instantiate_tts(name: str, settings: Settings) -> TTSProvider | None:
    if name == "mock":
        return MockTTSProvider()
    if name == "sarvam" and settings.sarvam_api_key.strip():
        return SarvamTTSProvider(
            api_key=settings.sarvam_api_key,
            model=settings.sarvam_tts_model,
            speaker=settings.sarvam_tts_speaker,
        )
    if name == "google":
        sa_path = settings.google_service_account_json_path.strip()
        if sa_path and Path(sa_path).is_file():
            return GoogleTTSProvider(service_account_json_path=sa_path)
        return None
    if name == "nvidia_nim" and settings.nvidia_api_key.strip():
        return NvidiaNimTTSProvider(
            api_key=settings.nvidia_api_key,
            endpoint_url=settings.nvidia_tts_url,
            function_id=settings.nvidia_tts_function_id,
            default_voice=settings.nvidia_tts_voice,
        )
    return None


def build_stt_provider(
    settings: Settings,
    *,
    provider_override: str | None = None,
    with_fallback: bool = True,
) -> STTProvider:
    """Instantiate configured `STTProvider`, optionally wrapped with a mid-call fallback."""
    chosen = provider_override or settings.stt_provider
    primary = _instantiate_stt(chosen, settings)
    if primary is None:
        raise ValueError(f"STT provider '{chosen}' is missing required credentials.")
    if not with_fallback or chosen == "mock" or settings.stt_fallback_provider in {"none", chosen}:
        return primary
    fallback = _instantiate_stt(settings.stt_fallback_provider, settings)
    return FallbackSTTProvider(primary=primary, fallback=fallback)


def build_tts_provider(
    settings: Settings,
    *,
    provider_override: str | None = None,
    with_fallback: bool = True,
) -> TTSProvider:
    """Instantiate configured `TTSProvider`, optionally wrapped with a mid-call fallback."""
    chosen = provider_override or settings.tts_provider
    primary = _instantiate_tts(chosen, settings)
    if primary is None:
        raise ValueError(f"TTS provider '{chosen}' is missing required credentials.")
    if not with_fallback or chosen == "mock" or settings.tts_fallback_provider in {"none", chosen}:
        return primary
    fallback = _instantiate_tts(settings.tts_fallback_provider, settings)
    return FallbackTTSProvider(primary=primary, fallback=fallback)
