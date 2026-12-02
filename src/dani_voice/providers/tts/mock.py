"""Deterministic mock Text-to-Speech adapter for offline tests."""

from __future__ import annotations

from typing import Literal

from dani_voice.providers.base import TTSProvider, TTSResult
from dani_voice.utils.audio import generate_silence_or_tone_pcm16


class MockTTSProvider(TTSProvider):
    """Generates silent/tone PCM16 audio frames locally without network calls."""

    provider_name = "mock"

    def __init__(self, *, duration_sec: float = 0.2, freq_hz: float = 0.0) -> None:
        self._duration_sec = duration_sec
        self._freq_hz = freq_hz
        self.calls: list[tuple[str, int]] = []

    async def synthesize(
        self,
        text: str,
        language: Literal["hi", "en", "hinglish"] = "hinglish",
        voice_id: str | None = None,
        sample_rate: int = 16000,
    ) -> TTSResult:
        """Return deterministic PCM16 bytes sized proportionally or to `duration_sec`."""
        self.calls.append((text, sample_rate))
        pcm = generate_silence_or_tone_pcm16(
            duration_sec=self._duration_sec,
            sample_rate=sample_rate,
            freq_hz=self._freq_hz,
        )
        return TTSResult(
            audio_bytes=pcm,
            sample_rate=sample_rate,
            encoding="pcm16",
            char_count=len(text),
            latency_ms=2.0,
            estimated_cost_usd=0.0,
        )

    async def health_check(self) -> tuple[bool, str]:
        """Mock TTS is always healthy."""
        return True, "mock TTS ready"
