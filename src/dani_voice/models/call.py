"""Pydantic models for call state, dialogue turns, latency, and audit logging."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class CallState(str, Enum):
    """Deterministic states governing the tele-caller conversation flow."""

    INIT = "INIT"
    GREETING_AND_DISCLOSURE = "GREETING_AND_DISCLOSURE"
    LANGUAGE_AND_INTENT_CHECK = "LANGUAGE_AND_INTENT_CHECK"
    QUALIFY_REQUIREMENT = "QUALIFY_REQUIREMENT"
    ANSWER_AND_GROUND = "ANSWER_AND_GROUND"
    OFFER_SITE_VISIT = "OFFER_SITE_VISIT"
    CONFIRM_SITE_VISIT = "CONFIRM_SITE_VISIT"
    CALLBACK_SCHEDULED = "CALLBACK_SCHEDULED"
    OPT_OUT_DND = "OPT_OUT_DND"
    CLOSING = "CLOSING"
    ENDED = "ENDED"


CallDirection = Literal["outbound", "inbound"]


class ChatMessage(BaseModel):
    """Single message entry passed to an LLM provider, supporting tool calls and results."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[dict[str, object]] = Field(default_factory=list)
    tool_name: str | None = None
    tool_response: dict[str, object] | None = None


class LatencyMetrics(BaseModel):
    """Per-turn stage timings in milliseconds."""

    stt_ms: float = 0.0
    llm_ms: float = 0.0
    tts_ms: float = 0.0
    total_ms: float = 0.0


class TurnRecord(BaseModel):
    """Single spoken turn logged in the call audit trail."""

    turn_index: int
    timestamp: datetime
    state: CallState
    speaker: Literal["agent", "lead"]
    text: str
    language: Literal["hi", "en", "hinglish", "unknown"]
    latency_ms: LatencyMetrics = Field(default_factory=LatencyMetrics)
    estimated_cost_usd: float = 0.0


class CallTotals(BaseModel):
    """Aggregate call latency and cost metrics."""

    avg_agent_turn_latency_ms: float = 0.0
    p95_agent_turn_latency_ms: float = 0.0
    total_estimated_cost_usd: float = 0.0


class CallAuditLog(BaseModel):
    """Full masked audit record written for every completed call."""

    call_id: str
    lead_id: str
    phone_masked: str
    direction: CallDirection
    providers: dict[str, str] = Field(default_factory=dict)
    started_at: datetime
    ended_at: datetime | None = None
    duration_sec: float = 0.0
    final_state: CallState = CallState.INIT
    outcome: str = "in_progress"
    disclosure_delivered: bool = False
    turns: list[TurnRecord] = Field(default_factory=list)
    totals: CallTotals = Field(default_factory=CallTotals)
