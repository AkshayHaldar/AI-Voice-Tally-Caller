"""Deterministic mock Speech-to-Text adapter for offline tests."""

from __future__ import annotations

from collections.abc import Sequence

from dani_voice.providers.base import STTProvider, STTResult
from dani_voice.utils.audio import audio_duration_seconds


class MockSTTProvider(STTProvider):
    """Returns scripted transcriptions or a deterministic dummy Hinglish line."""

    provider_name = "mock"

    def __init__(self, scripted_texts: Sequence[str] | None = None) -> None:
        self._scripted = list(scripted_texts or [])
        self.calls: list[tuple[int, int]] = []

    async def transcribe(
        self,
        audio_bytes: bytes,
        sample_rate: int = 16000,
        language_hints: list[str] | None = None,
    ) -> STTResult:
        """Return next scripted text or a deterministic Hinglish sample."""
        self.calls.append((len(audio_bytes), sample_rate))
        text = self._scripted.pop(0) if self._scripted else "Haan boliye, mera naam Rahul hai."
        return STTResult(
            text=text,
            detected_language="hinglish",
            confidence=0.99,
            audio_duration_sec=audio_duration_seconds(audio_bytes, sample_rate=sample_rate),
            latency_ms=2.0,
            estimated_cost_usd=0.0,
        )

    async def health_check(self) -> tuple[bool, str]:
        """Mock STT is always healthy."""
        return True, "mock STT ready"
