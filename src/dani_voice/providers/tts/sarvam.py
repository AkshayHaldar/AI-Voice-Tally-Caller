"""Sarvam AI Text-to-Speech adapter (`bulbul:v3` / `bulbul:v4-flash`) with streaming support."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import AsyncIterator
from typing import Any, Literal

import httpx

from dani_voice.providers.base import TTSProvider, TTSResult
from dani_voice.utils.audio import wav_bytes_to_pcm16
from dani_voice.utils.cost import estimate_tts_cost_usd


def _sarvam_lang_code(language: Literal["hi", "en", "hinglish"]) -> str:
    return "en-IN" if language == "en" else "hi-IN"


class SarvamTTSProvider(TTSProvider):
    """Sarvam Bulbul TTS adapter tuned for natural Indian conversational prosody."""

    provider_name = "sarvam"

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "bulbul:v3",
        speaker: str = "priya",
        pace: float = 1.02,
        temperature: float = 0.65,
        enable_preprocessing: bool = True,
        timeout_sec: float = 15.0,
    ) -> None:
        if not api_key.strip():
            raise ValueError("SarvamTTSProvider requires a non-empty api_key.")
        self._api_key = api_key.strip()
        self._model = model
        self._speaker = speaker
        self._pace = pace
        self._temperature = temperature
        self._enable_preprocessing = enable_preprocessing
        self._timeout = timeout_sec

    async def synthesize(
        self,
        text: str,
        language: Literal["hi", "en", "hinglish"] = "hinglish",
        voice_id: str | None = None,
        sample_rate: int = 16000,
    ) -> TTSResult:
        """Synthesize `text` to mono PCM16 audio via Sarvam REST `/text-to-speech`."""
        speaker = voice_id or self._speaker
        payload: dict[str, Any] = {
            "target_language_code": _sarvam_lang_code(language),
            "speaker": speaker,
            "model": self._model,
            "speech_sample_rate": sample_rate,
            "pace": self._pace,
            "temperature": self._temperature,
            "enable_preprocessing": self._enable_preprocessing,
        }
        if self._model == "bulbul:v2":
            payload["inputs"] = [text]
        else:
            payload["text"] = text

        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                "https://api.sarvam.ai/text-to-speech",
                headers={"api-subscription-key": self._api_key},
                json=payload,
            )
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        if resp.status_code != 200:
            raise RuntimeError(f"Sarvam TTS HTTP {resp.status_code}: {resp.text[:300]}")

        audios = resp.json().get("audios") or []
        if not audios:
            raise RuntimeError("Sarvam TTS returned empty audios array.")

        wav_bytes = base64.b64decode(audios[0])
        pcm_bytes, actual_rate = wav_bytes_to_pcm16(wav_bytes, target_sample_rate=sample_rate)
        return TTSResult(
            audio_bytes=pcm_bytes,
            sample_rate=actual_rate,
            encoding="pcm16",
            char_count=len(text),
            latency_ms=latency_ms,
            estimated_cost_usd=estimate_tts_cost_usd(len(text), self.provider_name),
        )

    async def stream_synthesize(
        self,
        text: str,
        language: Literal["hi", "en", "hinglish"] = "hinglish",
        voice_id: str | None = None,
        sample_rate: int = 16000,
    ) -> AsyncIterator[TTSResult]:
        """Stream synthesized audio chunks via Sarvam WebSocket (`send_completion_event=true`)."""
        import websockets

        speaker = voice_id or self._speaker
        ws_url = (
            f"wss://api.sarvam.ai/text-to-speech/ws"
            f"?model={self._model}&send_completion_event=true"
        )
        t0 = time.perf_counter()
        first_chunk = True
        yielded_any = False

        try:
            async with websockets.connect(
                ws_url,
                additional_headers={"Api-Subscription-Key": self._api_key},
                open_timeout=6.0,
            ) as ws:
                await ws.send(
                    json.dumps(
                        {
                            "type": "config",
                            "data": {
                                "target_language_code": _sarvam_lang_code(language),
                                "speaker": speaker,
                                "speech_sample_rate": sample_rate,
                                "output_audio_codec": "linear16",
                                "pace": self._pace,
                                "temperature": self._temperature,
                                "enable_preprocessing": self._enable_preprocessing,
                            },
                        }
                    )
                )
                await ws.send(json.dumps({"type": "text", "data": {"text": text}}))
                await ws.send(json.dumps({"type": "flush"}))

                while True:
                    recv_timeout = 1.5 if yielded_any else 6.0
                    try:
                        raw_msg = await asyncio.wait_for(ws.recv(), timeout=recv_timeout)
                    except (TimeoutError, websockets.ConnectionClosed):
                        break

                    msg = json.loads(raw_msg)
                    msg_type = str(msg.get("type", "")).lower()
                    if msg_type == "audio":
                        b64_chunk = msg.get("data", {}).get("audio", "")
                        if not b64_chunk:
                            continue
                        raw_chunk = base64.b64decode(b64_chunk)
                        pcm_chunk, out_rate = wav_bytes_to_pcm16(
                            raw_chunk, target_sample_rate=sample_rate
                        )
                        ms = round((time.perf_counter() - t0) * 1000, 2) if first_chunk else 0.0
                        cost = (
                            estimate_tts_cost_usd(len(text), self.provider_name)
                            if first_chunk
                            else 0.0
                        )
                        first_chunk = False
                        yielded_any = True
                        yield TTSResult(
                            audio_bytes=pcm_chunk,
                            sample_rate=out_rate,
                            encoding="pcm16",
                            char_count=len(text),
                            latency_ms=ms,
                            estimated_cost_usd=cost,
                        )
                    elif msg_type == "error":
                        raise RuntimeError(f"Sarvam TTS WS error: {msg}")
                    elif msg_type in {"event", "final", "completion"}:
                        event_type = str(msg.get("data", {}).get("event_type", "")).lower()
                        if (
                            msg_type in {"final", "completion"}
                            or event_type in {"final", "done", "completed", "end"}
                        ):
                            break
        except (OSError, RuntimeError, TimeoutError, json.JSONDecodeError, websockets.WebSocketException):
            if not yielded_any:
                yield await self.synthesize(
                    text=text,
                    language=language,
                    voice_id=voice_id,
                    sample_rate=sample_rate,
                )

    async def health_check(self) -> tuple[bool, str]:
        """Verify Sarvam TTS key with a tiny phrase."""
        try:
            res = await self.synthesize("Namaste", language="hi", sample_rate=16000)
            return True, f"model={self._model}, speaker={self._speaker} ({res.latency_ms} ms)"
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)[:200]
