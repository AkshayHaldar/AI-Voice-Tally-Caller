"""Unit tests for fail-fast configuration loading and validation."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.config import ConfigurationError, load_settings  # noqa: E402


class ConfigTests(unittest.TestCase):
    """Verify environment variable validation rules."""

    def test_fails_fast_when_required_gemini_key_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "LLM_PROVIDER=gemini\n"
                "STT_PROVIDER=mock\n"
                "TTS_PROVIDER=mock\n"
                "LEAD_STORE_PROVIDER=local_json\n"
                "TELEPHONY_PROVIDER=mock\n",
                encoding="utf-8",
            )
            with self.assertRaises(ConfigurationError) as ctx:
                load_settings(env_path, use_os_env=False)
            self.assertIn("GEMINI_API_KEY", str(ctx.exception))

    def test_fails_fast_when_sarvam_key_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "LLM_PROVIDER=mock\n"
                "STT_PROVIDER=sarvam\n"
                "TTS_PROVIDER=sarvam\n"
                "LEAD_STORE_PROVIDER=local_json\n"
                "TELEPHONY_PROVIDER=mock\n",
                encoding="utf-8",
            )
            with self.assertRaises(ConfigurationError) as ctx:
                load_settings(env_path, use_os_env=False)
            self.assertIn("SARVAM_API_KEY", str(ctx.exception))

    def test_loads_valid_configuration_and_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sa_path = Path(tmp) / "sa.json"
            sa_path.write_text('{"client_email": "a@b.com", "private_key": "k"}', encoding="utf-8")

            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "LLM_PROVIDER=nvidia_nim\n"
                "NVIDIA_API_KEY=nvapi-test-token\n"
                "STT_PROVIDER=sarvam\n"
                "TTS_PROVIDER=sarvam\n"
                "SARVAM_API_KEY=sarvam-test-token\n"
                "LEAD_STORE_PROVIDER=google_sheets\n"
                "GOOGLE_SHEETS_ID=sheet123\n"
                f"GOOGLE_SERVICE_ACCOUNT_JSON_PATH={sa_path}\n"
                "TELEPHONY_PROVIDER=mock\n"
                "MAX_CALL_SECONDS=180\n"
                "DAILY_CALL_LIMIT=50\n",
                encoding="utf-8",
            )
            settings = load_settings(env_path, use_os_env=False)
            self.assertEqual(settings.llm_provider, "nvidia_nim")
            self.assertEqual(settings.max_call_seconds, 180)
            self.assertEqual(settings.daily_call_limit, 50)


if __name__ == "__main__":
    unittest.main()
