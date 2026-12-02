"""Health-check script verifying `.env` configuration and live provider credentials.

Usage:
    python scripts/check_setup.py
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.config import ConfigurationError, Settings, load_settings
from dani_voice.providers.factory import build_notifier
from dani_voice.utils.logger import get_logger

logger = get_logger("dani_voice.check_setup")
REQUEST_TIMEOUT_SEC = 12.0


async def _check_gemini(settings: Settings, *, include_inactive: bool = False) -> tuple[str, str]:
    if settings.llm_provider != "gemini" and not include_inactive:
        return "SKIP", f"inactive (LLM_PROVIDER={settings.llm_provider}; pass --all to probe)"
    if not settings.gemini_api_key.strip():
        return "SKIP", "GEMINI_API_KEY not set"
    headers = {"x-goog-api-key": settings.gemini_api_key.strip()}
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.gemini_model}:generateContent"
    )
    payload = {
        "contents": [{"parts": [{"text": "Reply with OK"}]}],
        "generationConfig": {"maxOutputTokens": 5, "temperature": 0.0},
    }
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SEC) as client:
            resp = await client.post(url, headers=headers, json=payload)
            ms = round((time.perf_counter() - t0) * 1000, 1)
            if resp.status_code == 200:
                return "PASS", f"model={settings.gemini_model} ({ms} ms)"
            detail = resp.text.replace("\n", " ").strip()[:400]
            if resp.status_code == 404:
                models_resp = await client.get(
                    "https://generativelanguage.googleapis.com/v1beta/models",
                    headers=headers,
                )
                if models_resp.status_code == 200:
                    flash_models = [
                        m.get("name", "").removeprefix("models/")
                        for m in models_resp.json().get("models", [])
                        if "flash" in m.get("name", "").lower()
                        and "generateContent" in m.get("supportedGenerationMethods", [])
                    ][:5]
                    if flash_models:
                        detail += f" | Available Flash models: {', '.join(flash_models)}"
            return "FAIL", f"HTTP {resp.status_code}: {detail}"
    except httpx.HTTPError as exc:
        return "FAIL", f"Network error ({type(exc).__name__}): {exc}"


async def _check_nvidia_nim(settings: Settings, *, include_inactive: bool = False) -> tuple[str, str]:
    if settings.llm_provider != "nvidia_nim" and not include_inactive:
        return "SKIP", f"inactive (LLM_PROVIDER={settings.llm_provider}; pass --all to probe)"
    if not settings.nvidia_api_key.strip():
        return "SKIP", "NVIDIA_API_KEY not set"
    base = settings.nvidia_base_url.rstrip("/")
    url = f"{base}/chat/completions"
    headers = {"Authorization": f"Bearer {settings.nvidia_api_key.strip()}"}
    payload = {
        "model": settings.nvidia_model,
        "messages": [{"role": "user", "content": "Reply with OK"}],
        "max_tokens": 5,
        "temperature": 0.0,
    }
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SEC) as client:
            resp = await client.post(url, headers=headers, json=payload)
            ms = round((time.perf_counter() - t0) * 1000, 1)
            if resp.status_code == 200:
                return "PASS", f"model={settings.nvidia_model} ({ms} ms)"
            detail = resp.text.replace("\n", " ").strip()[:400]
            if resp.status_code in {404, 410}:
                models_resp = await client.get(f"{base}/models", headers=headers)
                if models_resp.status_code == 200:
                    raw_ids = [m.get("id", "") for m in models_resp.json().get("data", []) if m.get("id")]
                    skip_terms = ("embed", "rerank", "guard", "shield", "ocr", "parse", "deplot", "detector")
                    chat_terms = ("llama", "nemotron", "qwen", "mistral", "gemma", "deepseek", "kimi", "minimax")
                    filtered = [
                        mid for mid in raw_ids if not any(t in mid.lower() for t in skip_terms)
                    ]
                    preferred = [
                        mid for mid in filtered if any(t in mid.lower() for t in chat_terms)
                    ][:12]
                    candidates = preferred or filtered[:12]
                    if candidates:
                        detail += f" | Active models sample: {', '.join(candidates)}"
                else:
                    detail += f" | (/models HTTP {models_resp.status_code})"
            return "FAIL", f"HTTP {resp.status_code}: {detail}"
    except httpx.HTTPError as exc:
        return "FAIL", f"Network error ({type(exc).__name__}): {exc}"


async def _check_sarvam(settings: Settings) -> tuple[str, str]:
    if not settings.sarvam_api_key.strip():
        return "SKIP", "SARVAM_API_KEY not set"
    url = "https://api.sarvam.ai/text-to-speech"
    model = settings.sarvam_tts_model.strip()
    payload: dict[str, object] = {
        "target_language_code": "hi-IN",
        "speaker": settings.sarvam_tts_speaker,
        "model": model,
    }
    if model == "bulbul:v2":
        payload["inputs"] = ["Namaste"]
    else:
        payload["text"] = "Namaste"

    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SEC) as client:
            resp = await client.post(
                url,
                headers={"api-subscription-key": settings.sarvam_api_key.strip()},
                json=payload,
            )
        ms = round((time.perf_counter() - t0) * 1000, 1)
        if resp.status_code == 200:
            return "PASS", f"tts_model={model}, speaker={settings.sarvam_tts_speaker} ({ms} ms)"
        detail = resp.text.replace("\n", " ").strip()[:400]
        return "FAIL", f"HTTP {resp.status_code}: {detail}"
    except httpx.HTTPError as exc:
        return "FAIL", f"Network error ({type(exc).__name__}): {exc}"


async def _check_google_sheets(settings: Settings) -> tuple[str, str]:
    sa_path = settings.google_service_account_json_path.strip()
    sheet_id = settings.google_sheets_id.strip()
    if not sa_path and not sheet_id:
        return "SKIP", "GOOGLE_SHEETS_ID and GOOGLE_SERVICE_ACCOUNT_JSON_PATH not set"
    if not sa_path or not sheet_id:
        return "FAIL", "Both GOOGLE_SHEETS_ID and GOOGLE_SERVICE_ACCOUNT_JSON_PATH must be set"

    sa_file = Path(sa_path)
    if not sa_file.is_file():
        return "FAIL", f"Service account JSON file not found: {sa_path}"

    try:
        sa_data = json.loads(sa_file.read_text(encoding="utf-8"))
        if "client_email" not in sa_data or "private_key" not in sa_data:
            return "FAIL", "Service account JSON missing client_email or private_key"
    except (OSError, json.JSONDecodeError) as exc:
        return "FAIL", f"Invalid service account JSON: {exc}"

    try:
        import google.auth.crypt  # type: ignore[import-not-found]
        import google.auth.jwt  # type: ignore[import-not-found]
    except ImportError as exc:
        return "FAIL", f"google-auth is missing ({exc}); run `pip install -r requirements.txt`"

    t0 = time.perf_counter()
    try:
        now = int(time.time())
        token_uri = sa_data.get("token_uri", "https://oauth2.googleapis.com/token")
        signer = google.auth.crypt.RSASigner.from_service_account_info(sa_data)
        assertion = google.auth.jwt.encode(
            signer,
            {
                "iss": sa_data["client_email"],
                "scope": "https://www.googleapis.com/auth/spreadsheets.readonly",
                "aud": token_uri,
                "iat": now,
                "exp": now + 3600,
            },
        )
        if isinstance(assertion, bytes):
            assertion_str = assertion.decode("utf-8")
        else:
            assertion_str = str(assertion)

        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SEC) as client:
            token_resp = await client.post(
                token_uri,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion_str,
                },
            )
            if token_resp.status_code != 200:
                return "FAIL", f"OAuth token HTTP {token_resp.status_code}: {token_resp.text[:300]}"
            access_token = token_resp.json()["access_token"]

            url = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}?fields=properties.title"
            resp = await client.get(
                url,
                headers={"Authorization": f"Bearer {access_token}"},
            )
        ms = round((time.perf_counter() - t0) * 1000, 1)
        if resp.status_code == 200:
            title = resp.json().get("properties", {}).get("title", "unknown")
            return "PASS", f"sheet='{title}' ({ms} ms)"
        return "FAIL", f"HTTP {resp.status_code}: {resp.text[:300]}"
    except Exception as exc:  # noqa: BLE001
        return "FAIL", f"Google Sheets check failed: {exc}"


async def _check_telephony(settings: Settings) -> tuple[str, str]:
    provider = settings.telephony_provider
    if provider == "mock":
        return "PASS", "mock telephony selected (no live call placed)"

    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SEC) as client:
            if provider == "twilio":
                url = (
                    f"https://api.twilio.com/2010-04-01/Accounts/"
                    f"{settings.telephony_account_sid}.json"
                )
                resp = await client.get(
                    url,
                    auth=(settings.telephony_account_sid, settings.telephony_auth_token),
                )
            elif provider == "exotel":
                subdomain = settings.telephony_subdomain.strip().rstrip("/")
                url = f"https://{subdomain}/v1/Accounts/{settings.telephony_account_sid}"
                resp = await client.get(
                    url,
                    auth=(settings.telephony_api_key, settings.telephony_api_secret),
                )
            else:
                return "FAIL", f"Unsupported telephony provider: {provider}"
        ms = round((time.perf_counter() - t0) * 1000, 1)
        if resp.status_code == 200:
            return "PASS", f"provider={provider} ({ms} ms)"
        return "FAIL", f"provider={provider} HTTP {resp.status_code}: {resp.text[:160]}"
    except httpx.HTTPError as exc:
        return "FAIL", f"provider={provider} network error: {exc}"


async def _check_notifier(settings: Settings) -> tuple[str, str]:
    if not settings.alerts_enabled or settings.notifier_provider == "none":
        return "SKIP", "alerts disabled (ALERTS_ENABLED=false or NOTIFIER_PROVIDER=none)"
    if settings.notifier_provider in {"console", "smtp", "telegram"}:
        t0 = time.perf_counter()
        ok, detail = await build_notifier(settings).health_check()
        ms = round((time.perf_counter() - t0) * 1000, 1)
        return ("PASS" if ok else "FAIL"), f"{detail} ({ms} ms)"
    url = settings.notifier_webhook_url.strip()
    if not url:
        return "FAIL", "NOTIFIER_WEBHOOK_URL not set"
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SEC) as client:
            resp = await client.head(url)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        if resp.status_code < 500:
            return "PASS", f"webhook reachable HTTP {resp.status_code} ({ms} ms)"
        return "FAIL", f"webhook HTTP {resp.status_code}"
    except httpx.HTTPError as exc:
        return "FAIL", f"webhook network error: {exc}"


async def run_checks(settings: Settings, *, include_inactive: bool = False) -> int:
    """Execute one tiny probe for every active (or `--all`) provider and print PASS/FAIL."""
    checks: list[tuple[str, Callable[[Settings], Awaitable[tuple[str, str]]]]] = [
        ("Gemini LLM", lambda s: _check_gemini(s, include_inactive=include_inactive)),
        ("NVIDIA NIM LLM", lambda s: _check_nvidia_nim(s, include_inactive=include_inactive)),
        ("Sarvam STT/TTS", _check_sarvam),
        ("Google Sheets LeadStore", _check_google_sheets),
        ("Notifier", _check_notifier),
        ("Telephony", _check_telephony),
    ]

    print("Dani Enterprises — Provider Health Check")
    print("=" * 60)

    has_failure = False
    has_live_check = False

    for label, fn in checks:
        status, detail = await fn(settings)
        if status == "FAIL":
            has_failure = True
        if status in {"PASS", "FAIL"}:
            has_live_check = True
        print(f"[{status:<4}] {label:<24} | {detail}")

    print("=" * 60)
    if has_failure:
        logger.error("Health check finished with failures.")
        return 1
    if not has_live_check:
        print("No provider keys configured to test.")
        return 1
    logger.info("All configured provider health checks passed.")
    return 0


def main() -> int:
    """Load settings fail-fast and run async provider checks."""
    parser = argparse.ArgumentParser(description="Verify configured provider credentials.")
    parser.add_argument(
        "--all",
        action="store_true",
        help="Also probe inactive backup provider keys present in .env",
    )
    args = parser.parse_args()

    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"[FAIL] Configuration validation\n{exc}", file=sys.stderr)
        return 1

    return asyncio.run(run_checks(settings, include_inactive=args.all))


if __name__ == "__main__":
    raise SystemExit(main())
