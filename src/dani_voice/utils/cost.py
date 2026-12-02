"""Provider cost estimation helpers for LLM, STT, and TTS turns."""

from __future__ import annotations


def estimate_llm_cost_usd(input_tokens: int, output_tokens: int, provider: str) -> float:
    """Estimate USD cost for a single LLM turn using conservative per-million token rates."""
    if provider == "mock":
        return 0.0
    input_rate_per_1m = 0.15
    output_rate_per_1m = 0.60
    return round(
        (input_tokens / 1_000_000) * input_rate_per_1m
        + (output_tokens / 1_000_000) * output_rate_per_1m,
        6,
    )


def estimate_stt_cost_usd(audio_duration_sec: float, provider: str) -> float:
    """Estimate USD cost for one STT utterance using published/conservative per-minute rates."""
    if provider == "mock" or audio_duration_sec <= 0:
        return 0.0
    rates_per_minute = {
        "sarvam": 0.0055,  # ~INR 0.45 / min (approx $0.0055/min)
        "google": 0.016,
        "nvidia_nim": 0.006,
    }
    per_min = rates_per_minute.get(provider, 0.01)
    return round((audio_duration_sec / 60.0) * per_min, 6)


def estimate_tts_cost_usd(char_count: int, provider: str) -> float:
    """Estimate USD cost for synthesizing `char_count` characters."""
    if provider == "mock" or char_count <= 0:
        return 0.0
    rates_per_1k_chars = {
        "sarvam": 0.018,  # ~INR 15 per 10k chars
        "google": 0.016,
        "nvidia_nim": 0.015,
    }
    per_1k = rates_per_1k_chars.get(provider, 0.018)
    return round((char_count / 1000.0) * per_1k, 6)
