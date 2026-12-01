"""Provider cost estimation helpers (placeholder rates for audit logging)."""

from __future__ import annotations


def estimate_llm_cost_usd(input_tokens: int, output_tokens: int, provider: str) -> float:
    """Estimate USD cost for a single LLM turn using conservative per-million token rates."""
    if provider == "mock":
        return 0.0
    # Conservative placeholder rates; update with exact contract pricing if needed.
    input_rate_per_1m = 0.15
    output_rate_per_1m = 0.60
    return round(
        (input_tokens / 1_000_000) * input_rate_per_1m
        + (output_tokens / 1_000_000) * output_rate_per_1m,
        6,
    )
