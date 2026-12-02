"""Optional experimental NVIDIA Speech NIM TTS adapter (`magpie-tts-multilingual`, Preview)."""

from __future__ import annotations

import time
from typing import Literal

import httpx

from dani_voice.providers.base import TTSProvider, TTSResult
from dani_voice.utils.audio import wav_bytes_to_pcm16
from dani_voice.utils.cost import estimate_tts_cost_usd


class NvidiaNimTTSProvider(TTSProvider):
    """Experimental NVIDIA Magpie TTS NIM HTTP adapter (never default)."""

    provider_name = "nvidia_nim"

    def __init__(
        self,
        *,
        api_key: str,
        endpoint_url: str = "",
        function_id: str = "",
        default_voice: str = "Magpie-Multilingual.HI-IN.Aria",
        timeout_sec: float = 20.0,
    ) -> None:
        if not api_key.strip():
            raise ValueError("NvidiaNimTTSProvider requires NVIDIA_API_KEY.")
        self._api_key = api_key.strip()
        self._endpoint_url = endpoint_url.strip()
        self._function_id = function_id.strip()
        self._default_voice = default_voice
        self._timeout = timeout_sec

    async def synthesize(
        self,
        text: str,
        language: Literal["hi", "en", "hinglish"] = "hinglish",
        voice_id: str | None = None,
        sample_rate: int = 16000,
    ) -> TTSResult:
        """Synthesize text via configured experimental NVIDIA TTS endpoint."""
        if not self._endpoint_url:
            raise RuntimeError(
                "Experimental NVIDIA TTS requires NVIDIA_TTS_URL to be configured in .env."
            )
        headers = {"Authorization": f"Bearer {self._api_key}"}
        if self._function_id:
            headers["NVCF-FUNCTION-ID"] = self._function_id

        lang_code = "en-US" if language == "en" else "hi-IN"
        payload = {
            "text": text,
            "language": lang_code,
            "voice": voice_id or self._default_voice,
            "sample_rate_hz": sample_rate,
        }
        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(self._endpoint_url, headers=headers, json=payload)
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        if resp.status_code != 200:
            raise RuntimeError(f"NVIDIA TTS HTTP {resp.status_code}: {resp.text[:300]}")

        pcm_bytes, actual_rate = wav_bytes_to_pcm16(resp.content, target_sample_rate=sample_rate)
        return TTSResult(
            audio_bytes=pcm_bytes,
            sample_rate=actual_rate,
            encoding="pcm16",
            char_count=len(text),
            latency_ms=latency_ms,
            estimated_cost_usd=estimate_tts_cost_usd(len(text), self.provider_name),
        )

    async def health_check(self) -> tuple[bool, str]:
        """Check whether experimental NVIDIA TTS endpoint is configured."""
        if not self._endpoint_url:
            return False, "Experimental NVIDIA_TTS_URL not set"
        return True, f"configured endpoint={self._endpoint_url} (Preview)"
