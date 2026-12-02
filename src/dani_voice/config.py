"""Environment configuration loader with fail-fast validation."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class ConfigurationError(RuntimeError):
    """Raised when required environment variables or credential files are missing or invalid."""


def _parse_dotenv_file(env_path: Path) -> dict[str, str]:
    """Parse a `.env` file using python-dotenv if installed, else a strict stdlib parser."""
    if not env_path.is_file():
        return {}
    try:
        from dotenv import dotenv_values

        raw = dotenv_values(env_path)
        return {k: v for k, v in raw.items() if k and v is not None}
    except ImportError:
        parsed: dict[str, str] = {}
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            if key:
                parsed[key] = value
        return parsed


class Settings(BaseModel):
    """Validated application configuration loaded from environment variables and `.env`."""

    # Active provider selectors
    llm_provider: Literal["gemini", "nvidia_nim", "mock"] = "gemini"
    stt_provider: Literal["sarvam", "google", "nvidia_nim", "mock"] = "sarvam"
    tts_provider: Literal["sarvam", "google", "nvidia_nim", "mock"] = "sarvam"
    stt_fallback_provider: Literal["sarvam", "google", "nvidia_nim", "mock", "none"] = "google"
    tts_fallback_provider: Literal["sarvam", "google", "nvidia_nim", "mock", "none"] = "google"
    lead_store_provider: Literal["google_sheets", "local_json", "webhook"] = "google_sheets"
    notifier_provider: Literal["none", "console", "smtp", "telegram", "webhook"] = "console"
    telephony_provider: Literal["exotel", "twilio", "mock"] = "mock"

    # LLM credentials
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"

    nvidia_api_key: str = ""
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    nvidia_model: str = "nvidia/nemotron-3.5-lightning-30b-a3b"

    # Optional experimental NVIDIA Speech NIM settings (Preview)
    nvidia_asr_url: str = ""
    nvidia_asr_function_id: str = ""
    nvidia_tts_url: str = ""
    nvidia_tts_function_id: str = ""
    nvidia_tts_voice: str = "Magpie-Multilingual.HI-IN.Aria"

    # Sarvam credentials
    sarvam_api_key: str = ""
    sarvam_stt_model: str = "saaras:v4"
    sarvam_stt_mode: str = "codemix"
    sarvam_tts_model: str = "bulbul:v3"
    sarvam_tts_speaker: str = "priya"

    # Google Cloud / Google Sheets
    google_sheets_id: str = ""
    google_sheets_worksheet: str = "Leads"
    google_service_account_json_path: str = ""

    # Telephony credentials
    telephony_account_sid: str = ""
    telephony_auth_token: str = ""
    telephony_api_key: str = ""
    telephony_api_secret: str = ""
    telephony_subdomain: str = ""
    telephony_caller_id: str = ""
    telephony_webhook_base_url: str = ""
    telephony_webhook_secret: str = ""

    # Notifier settings
    alerts_enabled: bool = True
    alert_include_full_phone: bool = False
    warm_digest_enabled: bool = True
    notifier_webhook_url: str = ""
    manager_default_name: str = "Sales Manager"

    # SMTP email alert settings
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_use_tls: bool = True
    alert_recipient_email: str = ""

    # Optional Telegram alert settings
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Local storage paths
    sqlite_db_path: str = "data/leads.db"
    dnc_csv_path: str = "data/dnc.csv"
    transcripts_dir: str = "data/transcripts"
    leads_backup_path: str = "data/leads_backup.jsonl"
    leads_json_path: str = "data/leads.local.json"

    # Operational & safety limits
    audio_sample_rate: Literal[8000, 16000] = 16000
    silence_prompt_seconds: float = Field(default=6.0, ge=2.0, le=30.0)
    silence_hangup_seconds: float = Field(default=12.0, ge=4.0, le=60.0)
    max_call_seconds: int = Field(default=180, ge=30, le=900)
    daily_call_limit: int = Field(default=50, ge=1, le=5000)
    calling_hours_start_ist: str = "09:00"
    calling_hours_end_ist: str = "20:00"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    environment: Literal["development", "staging", "production"] = "development"

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: str) -> str:
        return value.strip().upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _validate_required_provider_keys(self) -> Settings:
        missing: list[str] = []

        if self.llm_provider == "gemini" and not self.gemini_api_key.strip():
            missing.append("GEMINI_API_KEY (required when LLM_PROVIDER=gemini)")
        if self.llm_provider == "nvidia_nim" and not self.nvidia_api_key.strip():
            missing.append("NVIDIA_API_KEY (required when LLM_PROVIDER=nvidia_nim)")
        if (self.stt_provider == "nvidia_nim" or self.tts_provider == "nvidia_nim") and not (
            self.nvidia_api_key.strip()
        ):
            missing.append(
                "NVIDIA_API_KEY (required when STT_PROVIDER or TTS_PROVIDER is nvidia_nim)"
            )

        if (self.stt_provider == "sarvam" or self.tts_provider == "sarvam") and not (
            self.sarvam_api_key.strip()
        ):
            missing.append("SARVAM_API_KEY (required when STT_PROVIDER or TTS_PROVIDER is sarvam)")

        needs_google_sa = (
            self.lead_store_provider == "google_sheets"
            or self.stt_provider == "google"
            or self.tts_provider == "google"
        )
        if self.lead_store_provider == "google_sheets" and not self.google_sheets_id.strip():
            missing.append("GOOGLE_SHEETS_ID (required when LEAD_STORE_PROVIDER=google_sheets)")

        if needs_google_sa:
            sa_path = self.google_service_account_json_path.strip()
            if not sa_path:
                missing.append(
                    "GOOGLE_SERVICE_ACCOUNT_JSON_PATH "
                    "(required for Google Sheets / Google STT / Google TTS)"
                )
            elif not Path(sa_path).is_file():
                missing.append(
                    f"GOOGLE_SERVICE_ACCOUNT_JSON_PATH file not found at '{sa_path}'"
                )

        if self.alerts_enabled:
            if self.notifier_provider == "webhook" and not self.notifier_webhook_url.strip():
                missing.append("NOTIFIER_WEBHOOK_URL (required when NOTIFIER_PROVIDER=webhook)")
            elif self.notifier_provider == "smtp":
                if not self.smtp_host.strip():
                    missing.append("SMTP_HOST (required when NOTIFIER_PROVIDER=smtp)")
                if not self.alert_recipient_email.strip():
                    missing.append(
                        "ALERT_RECIPIENT_EMAIL (required when NOTIFIER_PROVIDER=smtp)"
                    )
            elif self.notifier_provider == "telegram":
                if not self.telegram_bot_token.strip():
                    missing.append(
                        "TELEGRAM_BOT_TOKEN (required when NOTIFIER_PROVIDER=telegram)"
                    )
                if not self.telegram_chat_id.strip():
                    missing.append(
                        "TELEGRAM_CHAT_ID (required when NOTIFIER_PROVIDER=telegram)"
                    )

        if self.telephony_provider == "twilio":
            for env_name, val in (
                ("TELEPHONY_ACCOUNT_SID", self.telephony_account_sid),
                ("TELEPHONY_AUTH_TOKEN", self.telephony_auth_token),
                ("TELEPHONY_CALLER_ID", self.telephony_caller_id),
            ):
                if not val.strip():
                    missing.append(f"{env_name} (required when TELEPHONY_PROVIDER=twilio)")
        elif self.telephony_provider == "exotel":
            for env_name, val in (
                ("TELEPHONY_ACCOUNT_SID", self.telephony_account_sid),
                ("TELEPHONY_API_KEY", self.telephony_api_key),
                ("TELEPHONY_API_SECRET", self.telephony_api_secret),
                ("TELEPHONY_SUBDOMAIN", self.telephony_subdomain),
                ("TELEPHONY_CALLER_ID", self.telephony_caller_id),
            ):
                if not val.strip():
                    missing.append(f"{env_name} (required when TELEPHONY_PROVIDER=exotel)")

        if missing:
            bullet_list = "\n  - ".join(missing)
            raise ValueError(
                "Missing or invalid configuration for active providers:\n"
                f"  - {bullet_list}\n"
                "Copy `.env.example` to `.env` and populate the required values."
            )
        return self


def load_settings(
    env_file: Path | str | None = None,
    *,
    use_os_env: bool = True,
) -> Settings:
    """Load `.env` and OS environment variables, validating required settings immediately.

    Args:
        env_file: Optional path to a `.env` file. Defaults to `<repo_root>/.env`.
        use_os_env: When True, OS environment variables take precedence over `.env`.

    Raises:
        ConfigurationError: If any required key is missing or fails type/range validation.
    """
    target_env = Path(env_file) if env_file is not None else PROJECT_ROOT / ".env"
    merged: dict[str, str] = _parse_dotenv_file(target_env)
    if use_os_env:
        for key, value in os.environ.items():
            merged[key] = value

    field_names = set(Settings.model_fields.keys())
    payload: dict[str, str] = {}
    for env_key, env_val in merged.items():
        lower_key = env_key.lower()
        if lower_key in field_names and env_val != "":
            payload[lower_key] = env_val

    try:
        return Settings.model_validate(payload)
    except ValidationError as exc:
        messages = [err.get("msg", str(err)) for err in exc.errors()]
        raise ConfigurationError("\n".join(messages)) from exc
