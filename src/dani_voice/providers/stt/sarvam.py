"""Sarvam AI Speech-to-Text adapter (`saaras:v4` / `saarika:v2.5`) with codemix Hinglish support."""

from __future__ import annotations

import base64
import json
import time
from collections.abc import AsyncIterator
from typing import Literal

import httpx

from dani_voice.providers.base import STTProvider, STTResult
from dani_voice.utils.audio import audio_duration_seconds, pcm16_to_wav_bytes
from dani_voice.utils.cost import estimate_stt_cost_usd


def _map_sarvam_language(lang_code: str | None) -> Literal["hi", "en", "hinglish", "unknown"]:
    if not lang_code:
        return "unknown"
    lowered = lang_code.lower()
    if lowered.startswith("hi"):
        return "hi"
    if lowered.startswith("en"):
        return "en"
    return "hinglish"


class SarvamSTTProvider(STTProvider):
    """Sarvam STT adapter supporting REST and WebSocket streaming at 8 kHz or 16 kHz."""

    provider_name = "sarvam"

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "saaras:v4",
        mode: str = "codemix",
        timeout_sec: float = 20.0,
    ) -> None:
        if not api_key.strip():
            raise ValueError("SarvamSTTProvider requires a non-empty api_key.")
        self._api_key = api_key.strip()
        self._model = model
        self._mode = mode
        self._timeout = timeout_sec

    async def transcribe(
        self,
        audio_bytes: bytes,
        sample_rate: int = 16000,
        language_hints: list[str] | None = None,
    ) -> STTResult:
        """Transcribe PCM16 (or WAV) audio via Sarvam REST `/speech-to-text`."""
        wav_bytes = (
            audio_bytes
            if audio_bytes.startswith(b"RIFF")
            else pcm16_to_wav_bytes(audio_bytes, sample_rate=sample_rate)
        )
        duration_sec = audio_duration_seconds(
            audio_bytes if not audio_bytes.startswith(b"RIFF") else audio_bytes[44:],
            sample_rate=sample_rate,
        )
        lang_param = (language_hints[0] if language_hints else "unknown")

        form_data: dict[str, str] = {
            "model": self._model,
            "language_code": lang_param,
        }
        if self._model.startswith("saaras"):
            form_data["mode"] = self._mode

        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                "https://api.sarvam.ai/speech-to-text",
                headers={"api-subscription-key": self._api_key},
                data=form_data,
                files={"file": ("utterance.wav", wav_bytes, "audio/wav")},
            )
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        if resp.status_code != 200:
            raise RuntimeError(f"Sarvam STT HTTP {resp.status_code}: {resp.text[:300]}")

        body = resp.json()
        text = str(body.get("transcript", "")).strip()
        detected = _map_sarvam_language(body.get("language_code"))
        return STTResult(
            text=text,
            detected_language=detected,
            confidence=0.9 if text else 0.0,
            audio_duration_sec=duration_sec,
            latency_ms=latency_ms,
            estimated_cost_usd=estimate_stt_cost_usd(duration_sec, self.provider_name),
        )

    async def stream_transcribe(
        self,
        audio_stream: AsyncIterator[bytes],
        sample_rate: int = 16000,
        language_hints: list[str] | None = None,
    ) -> AsyncIterator[STTResult]:
        """Stream PCM16 audio frames to Sarvam STT WebSocket, falling back to REST on error."""
        import websockets

        lang_code = language_hints[0] if language_hints else "unknown"
        ws_url = (
            f"wss://api.sarvam.ai/speech-to-text/ws"
            f"?language-code={lang_code}&model={self._model}&sample_rate={sample_rate}"
        )
        if self._model.startswith("saaras"):
            ws_url += f"&mode={self._mode}"

        collected = bytearray()
        t0 = time.perf_counter()
        try:
            async with websockets.connect(
                ws_url,
                additional_headers={"Api-Subscription-Key": self._api_key},
                open_timeout=8.0,
            ) as ws:
                async for chunk in audio_stream:
                    if not chunk:
                        continue
                    collected.extend(chunk)
                    b64_audio = base64.b64encode(chunk).decode("ascii")
                    await ws.send(
                        json.dumps(
                            {
                                "audio": {
                                    "data": b64_audio,
                                    "sample_rate": str(sample_rate),
                                    "encoding": "audio/wav",
                                }
                            }
                        )
                    )
                await ws.send(json.dumps({"type": "flush"}))
                raw_msg = await ws.recv()
                msg = json.loads(raw_msg)
                data = msg.get("data", msg) if isinstance(msg, dict) else {}
                text = str(data.get("transcript", "")).strip()
                duration_sec = audio_duration_seconds(bytes(collected), sample_rate=sample_rate)
                latency_ms = round((time.perf_counter() - t0) * 1000, 2)
                yield STTResult(
                    text=text,
                    detected_language=_map_sarvam_language(data.get("language_code")),
                    confidence=0.9 if text else 0.0,
                    audio_duration_sec=duration_sec,
                    latency_ms=latency_ms,
                    estimated_cost_usd=estimate_stt_cost_usd(duration_sec, self.provider_name),
                )
        except (OSError, RuntimeError, TimeoutError, json.JSONDecodeError, websockets.WebSocketException):
            if not collected:
                async for chunk in audio_stream:
                    collected.extend(chunk)
            if collected:
                yield await self.transcribe(
                    bytes(collected),
                    sample_rate=sample_rate,
                    language_hints=language_hints,
                )

    async def health_check(self) -> tuple[bool, str]:
        """Verify Sarvam API key with a minimal silence WAV transcription call."""
        silence_wav = pcm16_to_wav_bytes(b"\x00\x00" * 1600, sample_rate=16000)
        try:
            await self.transcribe(silence_wav, sample_rate=16000)
            return True, f"model={self._model}, mode={self._mode}"
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)[:200]
