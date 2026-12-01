"""Application entrypoint scaffold (voice/webhook pipeline will be added in a later step)."""

from __future__ import annotations

from dani_voice.config import load_settings
from dani_voice.utils.logger import get_logger


def startup_check() -> None:
    """Validate configuration and initialize masked logging."""
    settings = load_settings()
    logger = get_logger("dani_voice.main", level=settings.log_level)
    logger.info(
        "Scaffold initialized (llm=%s, stt=%s, tts=%s, lead_store=%s, notifier=%s)",
        settings.llm_provider,
        settings.stt_provider,
        settings.tts_provider,
        settings.lead_store_provider,
        settings.notifier_provider,
    )


if __name__ == "__main__":
    startup_check()
