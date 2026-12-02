"""Google Cloud Speech-to-Text fallback adapter using service-account OAuth2."""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from typing import Literal

import httpx

from dani_voice.providers.base import STTProvider, STTResult
from dani_voice.utils.audio import audio_duration_seconds, wav_bytes_to_pcm16
from dani_voice.utils.cost import estimate_stt_cost_usd


async def _get_google_cloud_token(service_account_json_path: str) -> str:
    import google.auth.crypt
    import google.auth.jwt

    sa_data = json.loads(Path(service_account_json_path).read_text(encoding="utf-8"))
    now = int(time.time())
    token_uri = sa_data.get("token_uri", "https://oauth2.googleapis.com/token")
    signer = google.auth.crypt.RSASigner.from_service_account_info(sa_data)  # type: ignore[no-untyped-call]
    assertion = google.auth.jwt.encode(  # type: ignore[no-untyped-call]
        signer,
        {
            "iss": sa_data["client_email"],
            "scope": "https://www.googleapis.com/auth/cloud-platform",
            "aud": token_uri,
            "iat": now,
            "exp": now + 3600,
        },
    )
    assertion_str = assertion.decode("utf-8") if isinstance(assertion, bytes) else str(assertion)
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.post(
            token_uri,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion_str,
            },
        )
    if resp.status_code != 200:
        raise RuntimeError(f"Google OAuth HTTP {resp.status_code}: {resp.text[:200]}")
    return str(resp.json()["access_token"])


class GoogleSTTProvider(STTProvider):
    """Google Cloud Speech-to-Text REST v1 adapter (`hi-IN` + `en-IN` fallback)."""

    provider_name = "google"

    def __init__(
        self,
        *,
        service_account_json_path: str,
        timeout_sec: float = 20.0,
    ) -> None:
        if not service_account_json_path.strip():
            raise ValueError("GoogleSTTProvider requires a valid service_account_json_path.")
        self._sa_path = service_account_json_path.strip()
        self._timeout = timeout_sec

    async def transcribe(
        self,
        audio_bytes: bytes,
        sample_rate: int = 16000,
        language_hints: list[str] | None = None,
    ) -> STTResult:
        """Recognize PCM16 speech via Google Cloud Speech `speech:recognize`."""
        pcm_bytes, actual_rate = wav_bytes_to_pcm16(audio_bytes, target_sample_rate=sample_rate)
        duration_sec = audio_duration_seconds(pcm_bytes, sample_rate=actual_rate)
        primary_lang = language_hints[0] if language_hints and language_hints[0] != "unknown" else "hi-IN"
        model_name = "telephony" if actual_rate == 8000 else "default"

        payload = {
            "config": {
                "encoding": "LINEAR16",
                "sampleRateHertz": actual_rate,
                "languageCode": primary_lang,
                "alternativeLanguageCodes": ["en-IN", "hi-IN"],
                "enableAutomaticPunctuation": True,
                "model": model_name,
            },
            "audio": {"content": base64.b64encode(pcm_bytes).decode("ascii")},
        }

        t0 = time.perf_counter()
        token = await _get_google_cloud_token(self._sa_path)
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                "https://speech.googleapis.com/v1/speech:recognize",
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        if resp.status_code != 200:
            raise RuntimeError(f"Google STT HTTP {resp.status_code}: {resp.text[:300]}")

        results = resp.json().get("results") or []
        transcript_parts: list[str] = []
        confidence = 0.0
        detected: Literal["hi", "en", "hinglish", "unknown"] = "hinglish"
        for item in results:
            alts = item.get("alternatives") or []
            if alts:
                transcript_parts.append(str(alts[0].get("transcript", "")))
                confidence = max(confidence, float(alts[0].get("confidence", 0.0)))
            lang_tag = str(item.get("languageCode", "")).lower()
            if lang_tag.startswith("en"):
                detected = "en"
            elif lang_tag.startswith("hi"):
                detected = "hi"

        text = " ".join(p.strip() for p in transcript_parts if p.strip())
        return STTResult(
            text=text,
            detected_language=detected if text else "unknown",
            confidence=confidence,
            audio_duration_sec=duration_sec,
            latency_ms=latency_ms,
            estimated_cost_usd=estimate_stt_cost_usd(duration_sec, self.provider_name),
        )

    async def health_check(self) -> tuple[bool, str]:
        """Verify service account credentials and Speech-to-Text API access."""
        try:
            await _get_google_cloud_token(self._sa_path)
            return True, "google speech OAuth token ok"
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)[:200]
