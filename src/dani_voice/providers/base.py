"""Abstract provider interfaces so external vendors can be swapped via configuration."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any, Literal

from pydantic import BaseModel, Field

from dani_voice.models.call import ChatMessage
from dani_voice.models.lead import CallSheetRow, Lead, SiteVisitBooking


class STTResult(BaseModel):
    """Normalized Speech-to-Text response across STT vendors."""

    text: str
    detected_language: Literal["hi", "en", "hinglish", "unknown"] = "unknown"
    confidence: float = 0.0
    audio_duration_sec: float = 0.0
    latency_ms: float = 0.0
    estimated_cost_usd: float = 0.0


class ToolDefinition(BaseModel):
    """Provider-agnostic function/tool schema declaration."""

    name: str
    description: str
    parameters: dict[str, Any] = Field(default_factory=dict)


class ToolCall(BaseModel):
    """Normalized function/tool invocation emitted by an LLM provider."""

    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    call_id: str | None = None
    thought_signature: str | None = None


class LLMRequest(BaseModel):
    """Normalized request payload sent to any LLM backend."""

    system_prompt: str
    state_instruction: str
    conversation_history: list[ChatMessage] = Field(default_factory=list)
    grounded_facts: list[dict[str, Any]] = Field(default_factory=list)
    lead_context: dict[str, Any] = Field(default_factory=dict)
    tools: list[ToolDefinition] = Field(default_factory=list)
    preferred_language: Literal["hi", "en", "hinglish"] = "hinglish"
    max_tokens: int = 180


class LLMResponse(BaseModel):
    """Normalized structured output returned by an LLM backend."""

    reply_text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    intent: Literal[
        "answer",
        "ask_property_info",
        "book_visit",
        "request_callback",
        "opt_out",
        "unclear",
    ] = "unclear"
    extracted_slots: dict[str, Any] = Field(default_factory=dict)
    detected_language: Literal["hi", "en", "hinglish"] = "hinglish"
    needs_human_followup: bool = False
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    estimated_cost_usd: float = 0.0


class TTSResult(BaseModel):
    """Normalized Text-to-Speech output across TTS vendors."""

    audio_bytes: bytes
    sample_rate: int = 8000
    encoding: Literal["pcm16", "mulaw", "mp3", "wav"] = "wav"
    char_count: int = 0
    latency_ms: float = 0.0
    estimated_cost_usd: float = 0.0


class CallInitResult(BaseModel):
    """Normalized result returned when initiating an outbound call."""

    provider_call_id: str
    status: str


class NotificationEvent(BaseModel):
    """Event dispatched to a human sales manager or alert channel."""

    event_type: Literal[
        "site_visit_booked",
        "callback_requested",
        "hot_lead_escalation",
        "warm_daily_digest",
    ]
    lead_id: str
    lead_name: str
    phone_masked: str
    summary: str
    location: str = ""
    budget: str = ""
    bhk: str = ""
    timeline: str = ""
    visit_slot: str = ""
    lead_score: str = ""
    phone_e164: str | None = None
    booking: SiteVisitBooking | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class LLMStreamEvent(BaseModel):
    """Streaming chunk or final turn response emitted by `LLMProvider.stream_generate_turn`."""

    text_delta: str = ""
    done_response: LLMResponse | None = None


class LLMProvider(ABC):
    """Abstract interface for dialogue generation and slot extraction providers."""

    provider_name: str

    @abstractmethod
    async def generate_turn(self, request: LLMRequest) -> LLMResponse:
        """Generate a short, grounded conversational reply and extracted slots."""

    async def stream_generate_turn(self, request: LLMRequest) -> AsyncIterator[LLMStreamEvent]:
        """Stream partial text tokens then yield final `done_response`; defaults to non-streaming."""
        resp = await self.generate_turn(request)
        if resp.reply_text:
            yield LLMStreamEvent(text_delta=resp.reply_text)
        yield LLMStreamEvent(done_response=resp)

    @abstractmethod
    async def health_check(self) -> tuple[bool, str]:
        """Run a minimal API probe and return `(ok, detail_message)`."""


class STTProvider(ABC):
    """Abstract interface for Speech-to-Text providers."""

    provider_name: str

    @abstractmethod
    async def transcribe(
        self,
        audio_bytes: bytes,
        sample_rate: int = 8000,
        language_hints: list[str] | None = None,
    ) -> STTResult:
        """Transcribe an audio utterance into normalized text and language metadata."""

    async def stream_transcribe(
        self,
        audio_stream: AsyncIterator[bytes],
        sample_rate: int = 8000,
        language_hints: list[str] | None = None,
    ) -> AsyncIterator[STTResult]:
        """Optional streaming transcription; defaults to buffering chunks."""
        chunks: list[bytes] = []
        async for chunk in audio_stream:
            chunks.append(chunk)
        yield await self.transcribe(
            b"".join(chunks),
            sample_rate=sample_rate,
            language_hints=language_hints,
        )

    @abstractmethod
    async def health_check(self) -> tuple[bool, str]:
        """Run a minimal API probe and return `(ok, detail_message)`."""


class TTSProvider(ABC):
    """Abstract interface for Text-to-Speech providers."""

    provider_name: str

    @abstractmethod
    async def synthesize(
        self,
        text: str,
        language: Literal["hi", "en", "hinglish"] = "hinglish",
        voice_id: str | None = None,
        sample_rate: int = 8000,
    ) -> TTSResult:
        """Synthesize speech audio for the given short text."""

    async def stream_synthesize(
        self,
        text: str,
        language: Literal["hi", "en", "hinglish"] = "hinglish",
        voice_id: str | None = None,
        sample_rate: int = 8000,
    ) -> AsyncIterator[TTSResult]:
        """Stream synthesized audio chunks; defaults to yielding one full `synthesize` chunk."""
        yield await self.synthesize(
            text=text,
            language=language,
            voice_id=voice_id,
            sample_rate=sample_rate,
        )

    @abstractmethod
    async def health_check(self) -> tuple[bool, str]:
        """Run a minimal API probe and return `(ok, detail_message)`."""


class LeadStore(ABC):
    """Abstract interface for lead persistence, DND tracking, and visit records."""

    provider_name: str

    @abstractmethod
    async def get_lead(self, lead_id: str) -> Lead | None:
        """Fetch a single lead by its ID, or return None if missing."""

    @abstractmethod
    async def list_pending_outbound_leads(self, limit: int = 20) -> list[Lead]:
        """Return callable leads where consent is true and DND is false."""

    @abstractmethod
    async def update_lead(self, lead: Lead) -> None:
        """Persist updated qualification or dial metadata for a lead."""

    @abstractmethod
    async def mark_dnd(self, lead_id: str, reason: str) -> None:
        """Mark a lead as Do-Not-Disturb so they are never dialed again."""

    @abstractmethod
    async def record_site_visit(self, lead_id: str, booking: SiteVisitBooking) -> None:
        """Store a confirmed site visit booking on the lead record."""

    async def record_call_row(self, row: CallSheetRow) -> None:
        """Append one call outcome row (default no-op for stores without per-call sheet rows)."""
        return

    @abstractmethod
    async def health_check(self) -> tuple[bool, str]:
        """Verify store connectivity and return `(ok, detail_message)`."""


class Notifier(ABC):
    """Abstract interface for alerting human sales managers on bookings or escalations."""

    provider_name: str

    @abstractmethod
    async def notify(self, event: NotificationEvent) -> None:
        """Deliver a lead/booking notification to the configured manager channel."""

    async def send_digest(self, subject: str, body: str) -> None:
        """Deliver a formatted daily digest message; defaults to wrapping `notify`."""
        await self.notify(
            NotificationEvent(
                event_type="warm_daily_digest",
                lead_id="digest",
                lead_name=subject,
                phone_masked="N/A",
                summary=body,
            )
        )

    @abstractmethod
    async def health_check(self) -> tuple[bool, str]:
        """Verify notification channel configuration and return `(ok, detail_message)`."""


class TelephonyProvider(ABC):
    """Abstract interface for PSTN/SIP call control and media transport."""

    provider_name: str

    @abstractmethod
    async def initiate_outbound_call(
        self,
        to_number: str,
        call_session_id: str,
        webhook_url: str,
    ) -> CallInitResult:
        """Place an outbound call via the telephony vendor."""

    @abstractmethod
    async def send_audio(self, stream_id: str, audio_bytes: bytes, encoding: str) -> None:
        """Send outbound audio frames to an active call media stream."""

    @abstractmethod
    async def interrupt_audio(self, stream_id: str) -> None:
        """Clear buffered outbound audio when the caller barges in."""

    @abstractmethod
    async def hangup(self, provider_call_id: str) -> None:
        """Terminate an active call."""

    @abstractmethod
    def verify_webhook_signature(self, headers: dict[str, str], raw_body: bytes) -> bool:
        """Verify authenticity of an incoming telephony webhook request."""

    @abstractmethod
    async def health_check(self) -> tuple[bool, str]:
        """Verify telephony credentials and return `(ok, detail_message)`."""
