"""Google Cloud Text-to-Speech fallback adapter (`Neural2` / `Wavenet`)."""

from __future__ import annotations

import base64
import time
from typing import Literal

import httpx

from dani_voice.providers.base import TTSProvider, TTSResult
from dani_voice.providers.stt.google import _get_google_cloud_token
from dani_voice.utils.audio import wav_bytes_to_pcm16
from dani_voice.utils.cost import estimate_tts_cost_usd


class GoogleTTSProvider(TTSProvider):
    """Google Cloud Text-to-Speech REST adapter (`hi-IN` / `en-IN`, 8 kHz & 16 kHz)."""

    provider_name = "google"

    def __init__(
        self,
        *,
        service_account_json_path: str,
        timeout_sec: float = 20.0,
    ) -> None:
        if not service_account_json_path.strip():
            raise ValueError("GoogleTTSProvider requires a valid service_account_json_path.")
        self._sa_path = service_account_json_path.strip()
        self._timeout = timeout_sec

    async def synthesize(
        self,
        text: str,
        language: Literal["hi", "en", "hinglish"] = "hinglish",
        voice_id: str | None = None,
        sample_rate: int = 16000,
    ) -> TTSResult:
        """Synthesize text using Google Neural2 Indian voices (`LINEAR16` PCM)."""
        lang_code = "en-IN" if language == "en" else "hi-IN"
        voice_name = voice_id or ("en-IN-Neural2-A" if language == "en" else "hi-IN-Neural2-A")
        payload = {
            "input": {"text": text},
            "voice": {"languageCode": lang_code, "name": voice_name},
            "audioConfig": {
                "audioEncoding": "LINEAR16",
                "sampleRateHertz": sample_rate,
            },
        }

        t0 = time.perf_counter()
        token = await _get_google_cloud_token(self._sa_path)
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                "https://texttospeech.googleapis.com/v1/text:synthesize",
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        if resp.status_code != 200:
            raise RuntimeError(f"Google TTS HTTP {resp.status_code}: {resp.text[:300]}")

        audio_b64 = resp.json().get("audioContent", "")
        if not audio_b64:
            raise RuntimeError("Google TTS returned empty audioContent.")

        raw_bytes = base64.b64decode(audio_b64)
        pcm_bytes, actual_rate = wav_bytes_to_pcm16(raw_bytes, target_sample_rate=sample_rate)
        return TTSResult(
            audio_bytes=pcm_bytes,
            sample_rate=actual_rate,
            encoding="pcm16",
            char_count=len(text),
            latency_ms=latency_ms,
            estimated_cost_usd=estimate_tts_cost_usd(len(text), self.provider_name),
        )

    async def health_check(self) -> tuple[bool, str]:
        """Verify service account credentials and Cloud TTS endpoint."""
        try:
            await _get_google_cloud_token(self._sa_path)
            return True, "google TTS OAuth token ok"
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)[:200]
