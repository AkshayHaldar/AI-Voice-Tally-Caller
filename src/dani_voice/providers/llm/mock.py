"""Deterministic local mock LLM adapter for offline tests and `--mock` CLI demos."""

from __future__ import annotations

from collections.abc import Sequence

from dani_voice.providers.base import LLMProvider, LLMRequest, LLMResponse, ToolCall


class MockLLMProvider(LLMProvider):
    """Returns scripted `LLMResponse` objects in order, or generates simple deterministic turns."""

    provider_name = "mock"

    def __init__(self, scripted_responses: Sequence[LLMResponse] | None = None) -> None:
        self._scripted = list(scripted_responses or [])
        self.requests: list[LLMRequest] = []

    async def generate_turn(self, request: LLMRequest) -> LLMResponse:
        """Return next scripted response or a safe rule-based mock response."""
        self.requests.append(request)
        if self._scripted:
            return self._scripted.pop(0)

        last_user = next(
            (m.content for m in reversed(request.conversation_history) if m.role == "user"),
            "",
        ).lower()
        next_field = request.lead_context.get("next_field")

        if any(p in last_user for p in ("not interested", "mat call", "don't call")):
            return LLMResponse(
                reply_text="Maaf kijiye, main aapka number opt-out mark kar rahi hoon. Dhanyavaad!",
                tool_calls=[
                    ToolCall(name="mark_not_interested", arguments={}),
                    ToolCall(name="end_call", arguments={"reason": "not_interested"}),
                ],
                intent="opt_out",
                detected_language=request.preferred_language,
                latency_ms=1.0,
            )

        if "wrong number" in last_user:
            return LLMResponse(
                reply_text="Maaf kijiye wrong number ke liye, main call end kar rahi hoon.",
                tool_calls=[
                    ToolCall(name="mark_not_interested", arguments={}),
                    ToolCall(name="end_call", arguments={"reason": "wrong_number"}),
                ],
                intent="opt_out",
                detected_language=request.preferred_language,
                latency_ms=1.0,
            )

        if any(p in last_user for p in ("call later", "baad mein", "busy")):
            return LLMResponse(
                reply_text="Bilkul ji, hum baad mein call kar lenge. Dhanyavaad!",
                tool_calls=[
                    ToolCall(name="request_callback", arguments={"time": "later"}),
                    ToolCall(name="end_call", arguments={"reason": "callback_scheduled"}),
                ],
                intent="request_callback",
                detected_language=request.preferred_language,
                latency_ms=1.0,
            )

        if next_field:
            return LLMResponse(
                reply_text=f"Ji bilkul. Kripya apna {next_field.replace('_', ' ')} bataiye?",
                intent="answer",
                detected_language=request.preferred_language,
                latency_ms=1.0,
            )

        return LLMResponse(
            reply_text="Dhanyavaad, hamare sales manager jald hi aapse sampark karenge.",
            tool_calls=[
                ToolCall(name="handover_to_human", arguments={"reason": "qualification_complete"}),
                ToolCall(name="end_call", arguments={"reason": "visit_booked"}),
            ],
            intent="book_visit",
            detected_language=request.preferred_language,
            latency_ms=1.0,
        )

    async def health_check(self) -> tuple[bool, str]:
        """Mock provider is always healthy."""
        return True, "mock LLM ready"
