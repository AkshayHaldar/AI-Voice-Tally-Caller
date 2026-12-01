"""CLI entrypoint scaffold (voice simulator and outbound trigger will be added later)."""

from __future__ import annotations

from dani_voice.config import load_settings
from dani_voice.utils.logger import get_logger


def main() -> None:
    """Validate settings and report configured providers."""
    settings = load_settings()
    logger = get_logger("dani_voice.cli", level=settings.log_level)
    logger.info("CLI scaffold ready for Dani Enterprises (env=%s)", settings.environment)


if __name__ == "__main__":
    main()
