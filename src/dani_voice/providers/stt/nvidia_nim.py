"""Optional experimental NVIDIA Speech NIM ASR adapter (Preview — never default)."""

from __future__ import annotations

import time

import httpx

from dani_voice.providers.base import STTProvider, STTResult
from dani_voice.utils.audio import audio_duration_seconds, pcm16_to_wav_bytes
from dani_voice.utils.cost import estimate_stt_cost_usd


class NvidiaNimSTTProvider(STTProvider):
    """Experimental NVIDIA Riva/NIM ASR HTTP adapter (requires NVIDIA_ASR_URL + NVIDIA_API_KEY)."""

    provider_name = "nvidia_nim"

    def __init__(
        self,
        *,
        api_key: str,
        endpoint_url: str = "",
        function_id: str = "",
        timeout_sec: float = 20.0,
    ) -> None:
        if not api_key.strip():
            raise ValueError("NvidiaNimSTTProvider requires NVIDIA_API_KEY.")
        self._api_key = api_key.strip()
        self._endpoint_url = endpoint_url.strip()
        self._function_id = function_id.strip()
        self._timeout = timeout_sec

    async def transcribe(
        self,
        audio_bytes: bytes,
        sample_rate: int = 16000,
        language_hints: list[str] | None = None,
    ) -> STTResult:
        """Transcribe audio via configured experimental NVIDIA NIM ASR HTTP endpoint."""
        if not self._endpoint_url:
            raise RuntimeError(
                "Experimental NVIDIA ASR requires NVIDIA_ASR_URL to be configured in .env."
            )
        wav_bytes = (
            audio_bytes
            if audio_bytes.startswith(b"RIFF")
            else pcm16_to_wav_bytes(audio_bytes, sample_rate=sample_rate)
        )
        duration_sec = audio_duration_seconds(
            audio_bytes if not audio_bytes.startswith(b"RIFF") else audio_bytes[44:],
            sample_rate=sample_rate,
        )
        headers = {"Authorization": f"Bearer {self._api_key}"}
        if self._function_id:
            headers["NVCF-FUNCTION-ID"] = self._function_id

        lang = language_hints[0] if language_hints and language_hints[0] != "unknown" else "hi-IN"
        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                self._endpoint_url,
                headers=headers,
                data={"language": lang},
                files={"file": ("utterance.wav", wav_bytes, "audio/wav")},
            )
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        if resp.status_code != 200:
            raise RuntimeError(f"NVIDIA ASR HTTP {resp.status_code}: {resp.text[:300]}")
        text = str(resp.json().get("text", resp.json().get("transcript", ""))).strip()
        return STTResult(
            text=text,
            detected_language="hi" if text else "unknown",
            confidence=0.85 if text else 0.0,
            audio_duration_sec=duration_sec,
            latency_ms=latency_ms,
            estimated_cost_usd=estimate_stt_cost_usd(duration_sec, self.provider_name),
        )

    async def health_check(self) -> tuple[bool, str]:
        """Check whether experimental NVIDIA ASR endpoint is configured."""
        if not self._endpoint_url:
            return False, "Experimental NVIDIA_ASR_URL not set"
        return True, f"configured endpoint={self._endpoint_url} (Preview)"
