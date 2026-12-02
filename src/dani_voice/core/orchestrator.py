"""Text-in / text-out conversation orchestrator wiring LLM, tools, guardrails, and logging."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from dani_voice.core.guardrails import enforce_turn_guardrails
from dani_voice.core.knowledge_base import KnowledgeBase
from dani_voice.core.prompts import TOOL_DEFINITIONS, load_system_prompt
from dani_voice.core.state_machine import (
    ConversationStateMachine,
    ExecutedToolCall,
    is_abusive_message,
)
from dani_voice.models.call import (
    CallAuditLog,
    CallState,
    CallTotals,
    ChatMessage,
    LatencyMetrics,
    TurnRecord,
)
from dani_voice.models.lead import Lead
from dani_voice.providers.base import LLMProvider, LLMRequest, LLMResponse
from dani_voice.storage.dnc import is_opt_out_message
from dani_voice.utils.logger import write_call_audit_log

_CLAUSE_BOUNDARY_RE = re.compile(r"^(.*?[.!?।])(?:\s+(.*))?$", re.DOTALL)


@dataclass
class TurnOutput:
    """Result of processing a single conversation turn."""

    reply_text: str
    state: CallState
    language: str
    lead_score: str
    tool_calls: list[ExecutedToolCall] = field(default_factory=list)
    ended: bool = False
    llm_ms: float = 0.0
    estimated_cost_usd: float = 0.0
    guardrail_reasons: list[str] = field(default_factory=list)


class TextConversationOrchestrator:
    """Coordinates multi-turn text conversations with tool calling, guardrails, and audit logs."""

    def __init__(
        self,
        *,
        llm_provider: LLMProvider,
        lead: Lead,
        knowledge_base: KnowledgeBase,
        manager_name: str = "Sales Manager",
        company_name: str = "Dani Enterprises",
        system_prompt: str | None = None,
        call_id: str | None = None,
    ) -> None:
        self.llm = llm_provider
        self.kb = knowledge_base
        self.system_prompt = system_prompt or load_system_prompt(
            company_name=company_name,
            manager_name=manager_name,
        )
        self.state_machine = ConversationStateMachine(lead=lead, manager_name=manager_name)
        self.history: list[ChatMessage] = []
        self._turn_index = 0
        self._started_at = datetime.now(UTC)
        self.call_id = call_id or f"call_{self._started_at.strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}"
        self.audit_log = CallAuditLog(
            call_id=self.call_id,
            lead_id=lead.lead_id,
            phone_masked=lead.contact.phone_masked,
            direction="outbound",
            providers={"llm": llm_provider.provider_name},
            started_at=self._started_at,
        )

    def start_call(self) -> TurnOutput:
        """Emit Riya's mandatory opening disclosure and 2-minute permission prompt."""
        opening = self.state_machine.opening_message()
        self.history.append(ChatMessage(role="assistant", content=opening))
        self.audit_log.disclosure_delivered = True
        self._record_turn(
            speaker="agent",
            text=opening,
            llm_ms=0.0,
            cost_usd=0.0,
        )
        return TurnOutput(
            reply_text=opening,
            state=self.state_machine.state,
            language=self.state_machine.language,
            lead_score=self.state_machine.current_lead_score(),
        )

    async def handle_user_message(
        self,
        user_text: str,
        *,
        on_clause: Callable[[str], Awaitable[None]] | None = None,
    ) -> TurnOutput:
        """Process one caller utterance, execute any tool calls, apply guardrails, and reply.

        Args:
            user_text: Transcribed or typed caller utterance.
            on_clause: Optional async callback invoked as complete sentences/clauses stream in
                (checked through `enforce_turn_guardrails` before emission).
        """
        cleaned_input = user_text.strip()
        if not cleaned_input:
            prompt_again = "Maaf kijiye, aapki awaaz clear nahi aayi. Kya aap phir se bol sakte hain?"
            if on_clause is not None:
                await on_clause(prompt_again)
            return TurnOutput(
                reply_text=prompt_again,
                state=self.state_machine.state,
                language=self.state_machine.language,
                lead_score=self.state_machine.current_lead_score(),
            )

        self.state_machine.update_from_user_text(cleaned_input)
        self.history.append(ChatMessage(role="user", content=cleaned_input))
        self._record_turn(speaker="lead", text=cleaned_input, llm_ms=0.0, cost_usd=0.0)

        # Deterministic abusive-caller safety cut-off.
        if is_abusive_message(cleaned_input):
            abusive_tc = self.state_machine.apply_tool_call("end_call", {"reason": "abusive_caller"})
            closing = self._polite_closing("abusive_caller")
            self.history.append(ChatMessage(role="assistant", content=closing))
            self._record_turn(speaker="agent", text=closing, llm_ms=0.0, cost_usd=0.0)
            if on_clause is not None:
                await on_clause(closing)
            return TurnOutput(
                reply_text=closing,
                state=self.state_machine.state,
                language=self.state_machine.language,
                lead_score=self.state_machine.current_lead_score(),
                tool_calls=[abusive_tc],
                ended=True,
            )

        # Deterministic DND opt-out cut-off ("not interested", "stop calling", "do not call again").
        if is_opt_out_message(cleaned_input):
            opt_tc = self.state_machine.apply_tool_call("mark_not_interested", {})
            end_tc = self.state_machine.apply_tool_call("end_call", {"reason": "not_interested"})
            closing = self._polite_closing("not_interested")
            self.history.append(ChatMessage(role="assistant", content=closing))
            self._record_turn(speaker="agent", text=closing, llm_ms=0.0, cost_usd=0.0)
            if on_clause is not None:
                await on_clause(closing)
            return TurnOutput(
                reply_text=closing,
                state=self.state_machine.state,
                language=self.state_machine.language,
                lead_score=self.state_machine.current_lead_score(),
                tool_calls=[opt_tc, end_tc],
                ended=True,
            )

        grounded_facts = self.kb.search(cleaned_input)
        executed_tools: list[ExecutedToolCall] = []
        total_llm_ms = 0.0
        total_cost = 0.0
        raw_reply = ""
        streamed_clauses: list[str] = []
        history_checkpoint = len(self.history)
        allowed_user_blob = " ".join(
            [cleaned_input, self.state_machine.collected_fields.get("budget_range", "")]
        )

        # Up to 2 LLM rounds: initial turn -> optional tool execution -> follow-up spoken reply.
        try:
            for _round in range(2):
                request = LLMRequest(
                    system_prompt=self.system_prompt,
                    state_instruction=self.state_machine.build_state_instruction(),
                    conversation_history=list(self.history),
                    grounded_facts=grounded_facts,
                    lead_context={
                        "lead_id": self.state_machine.lead.lead_id,
                        "known_name_hint": self.state_machine.lead.contact.full_name,
                        "enquiry_property": self.state_machine.lead.source.enquiry_property,
                        "source_channel": self.state_machine.lead.source.channel,
                        "enquiry_date": self.state_machine.lead.source.enquiry_date,
                        "phone_masked": self.state_machine.lead.contact.phone_masked,
                        "collected_fields": dict(self.state_machine.collected_fields),
                        "next_field": self.state_machine.next_target_field(),
                        "lead_score": self.state_machine.current_lead_score(),
                    },
                    tools=TOOL_DEFINITIONS,
                    preferred_language=self.state_machine.language,
                    max_tokens=180,
                )
                if on_clause is not None:
                    response, round_clauses = await self._stream_round(
                        request=request,
                        grounded_facts=grounded_facts,
                        allowed_user_blob=allowed_user_blob,
                        on_clause=on_clause,
                        max_clauses_already=len(streamed_clauses),
                    )
                    streamed_clauses.extend(round_clauses)
                else:
                    response = await self.llm.generate_turn(request)

                total_llm_ms += response.latency_ms
                total_cost += response.estimated_cost_usd

                if response.tool_calls:
                    self.history.append(
                        ChatMessage(
                            role="assistant",
                            content=response.reply_text,
                            tool_calls=[
                                {
                                    "name": tc.name,
                                    "arguments": tc.arguments,
                                    "thought_signature": tc.thought_signature,
                                }
                                for tc in response.tool_calls
                            ],
                        )
                    )
                    for tc in response.tool_calls:
                        executed = self.state_machine.apply_tool_call(tc.name, tc.arguments)
                        executed_tools.append(executed)
                        self.history.append(
                            ChatMessage(
                                role="tool",
                                tool_name=executed.name,
                                tool_response=executed.result,
                            )
                        )
                    if response.reply_text.strip():
                        raw_reply = response.reply_text.strip()
                        break
                    if self.state_machine.ended:
                        raw_reply = self._polite_closing(
                            self.state_machine.end_reason or "completed"
                        )
                        break
                    continue

                raw_reply = response.reply_text.strip()
                break
        except Exception:
            del self.history[history_checkpoint:]
            raise

        if not raw_reply:
            if self.state_machine.ended:
                raw_reply = self._polite_closing(self.state_machine.end_reason or "completed")
            else:
                raw_reply = self.state_machine.next_question_text()

        guardrailed = enforce_turn_guardrails(
            raw_reply,
            grounded_facts=grounded_facts,
            language=self.state_machine.language,
            allowed_user_text=allowed_user_blob,
            next_question_fallback=(
                "" if self.state_machine.ended else self.state_machine.next_question_text()
            ),
        )

        if on_clause is not None and not streamed_clauses and guardrailed.text:
            await on_clause(guardrailed.text)

        # Ensure history closes with spoken assistant reply if the loop broke after tool calls.
        if not self.history or self.history[-1].role != "assistant" or not self.history[-1].content:
            self.history.append(ChatMessage(role="assistant", content=guardrailed.text))

        self._record_turn(
            speaker="agent",
            text=guardrailed.text,
            llm_ms=round(total_llm_ms, 2),
            cost_usd=round(total_cost, 6),
        )

        return TurnOutput(
            reply_text=guardrailed.text,
            state=self.state_machine.state,
            language=self.state_machine.language,
            lead_score=self.state_machine.current_lead_score(),
            tool_calls=executed_tools,
            ended=self.state_machine.ended,
            llm_ms=round(total_llm_ms, 2),
            estimated_cost_usd=round(total_cost, 6),
            guardrail_reasons=guardrailed.reasons,
        )

    async def _stream_round(
        self,
        *,
        request: LLMRequest,
        grounded_facts: list[dict[str, object]],
        allowed_user_blob: str,
        on_clause: Callable[[str], Awaitable[None]],
        max_clauses_already: int,
    ) -> tuple[LLMResponse, list[str]]:
        """Stream LLM text deltas into safe sentence clauses for TTS playback."""
        buffer = ""
        emitted: list[str] = []
        question_sent = False
        final_response: LLMResponse | None = None

        async for event in self.llm.stream_generate_turn(request):
            if event.text_delta:
                buffer += event.text_delta
                while True:
                    match = _CLAUSE_BOUNDARY_RE.match(buffer.lstrip())
                    if not match:
                        break
                    sentence = match.group(1).strip()
                    remainder = match.group(2) or ""
                    # Merge tiny 1-2 word openers ("Bilkul!", "Great!") with the next sentence
                    # without altering whitespace in `buffer`.
                    if len(sentence) < 25:
                        break
                    buffer = remainder
                    if max_clauses_already + len(emitted) >= 2:
                        continue
                    if "?" in sentence and question_sent:
                        continue
                    checked = enforce_turn_guardrails(
                        sentence,
                        grounded_facts=grounded_facts,
                        language=self.state_machine.language,
                        allowed_user_text=allowed_user_blob,
                        next_question_fallback="",
                    )
                    if checked.text:
                        if "?" in checked.text:
                            question_sent = True
                        emitted.append(checked.text)
                        await on_clause(checked.text)
            if event.done_response is not None:
                final_response = event.done_response

        if final_response is None:
            final_response = LLMResponse(reply_text=buffer.strip())

        if (
            not final_response.tool_calls
            and buffer.strip()
            and (max_clauses_already + len(emitted)) < 2
            and not ("?" in buffer and question_sent)
        ):
            checked = enforce_turn_guardrails(
                buffer.strip(),
                grounded_facts=grounded_facts,
                language=self.state_machine.language,
                allowed_user_text=allowed_user_blob,
                next_question_fallback="",
            )
            if checked.text:
                emitted.append(checked.text)
                await on_clause(checked.text)

        return final_response, emitted

    def finalize_call(self, logs_dir: Path | str = Path("logs/calls")) -> Path:
        """Compute call latency/cost totals and persist the masked JSONL audit log."""
        ended_at = datetime.now(UTC)
        self.audit_log.ended_at = ended_at
        self.audit_log.duration_sec = round((ended_at - self._started_at).total_seconds(), 2)
        self.audit_log.final_state = self.state_machine.state
        self.audit_log.outcome = self._derive_outcome()

        agent_latencies = sorted(
            t.latency_ms.total_ms
            for t in self.audit_log.turns
            if t.speaker == "agent" and t.latency_ms.total_ms > 0
        )
        avg_ms = (
            round(sum(agent_latencies) / len(agent_latencies), 2) if agent_latencies else 0.0
        )
        p95_ms = (
            agent_latencies[min(len(agent_latencies) - 1, int(0.95 * len(agent_latencies)))]
            if agent_latencies
            else 0.0
        )
        total_cost = round(sum(t.estimated_cost_usd for t in self.audit_log.turns), 6)
        self.audit_log.totals = CallTotals(
            avg_agent_turn_latency_ms=avg_ms,
            p95_agent_turn_latency_ms=p95_ms,
            total_estimated_cost_usd=total_cost,
        )
        return write_call_audit_log(self.audit_log, base_dir=logs_dir)

    def _derive_outcome(self) -> str:
        if self.state_machine.lead.site_visit.booked:
            return f"visit_booked:{self.state_machine.current_lead_score()}"
        if self.state_machine.not_interested:
            return f"not_interested:{self.state_machine.current_lead_score()}"
        if self.state_machine.callback_time:
            return f"callback:{self.state_machine.current_lead_score()}"
        if self.state_machine.handover_reason:
            return f"handover:{self.state_machine.current_lead_score()}"
        return f"ended:{self.state_machine.current_lead_score()}"

    def _polite_closing(self, reason: str) -> str:
        lang = self.state_machine.language
        if reason == "abusive_caller":
            if lang == "en":
                return "I am ending this call now. Thank you."
            return "Main yeh call abhi end kar rahi hoon. Dhanyavaad."
        if reason in {"not_interested", "wrong_number"}:
            if lang == "en":
                return "Sorry for the inconvenience, I will update your preference. Have a good day!"
            return "Disturbance ke liye maafi chahti hoon, hum dobara call nahi karenge. Shubh din!"
        if reason == "visit_booked":
            if lang == "en":
                return (
                    f"Your site visit is confirmed, and {self.state_machine.manager_name} will "
                    "assist you there. Have a great day!"
                )
            return (
                f"Aapki site visit confirm ho gayi hai aur {self.state_machine.manager_name} aapse "
                "coordinate karenge. Dhanyavaad!"
            )
        if lang == "en":
            return f"Thank you for your time. {self.state_machine.manager_name} will follow up with you shortly."
        return f"Aapke samay ke liye dhanyavaad. {self.state_machine.manager_name} jaldi hi aapse sampark karenge."

    def _record_turn(
        self,
        *,
        speaker: str,
        text: str,
        llm_ms: float,
        cost_usd: float,
    ) -> None:
        self._turn_index += 1
        self.audit_log.turns.append(
            TurnRecord(
                turn_index=self._turn_index,
                timestamp=datetime.now(UTC),
                state=self.state_machine.state,
                speaker=speaker,  # type: ignore[arg-type]
                text=text,
                language=self.state_machine.language,
                latency_ms=LatencyMetrics(llm_ms=llm_ms, total_ms=llm_ms),
                estimated_cost_usd=cost_usd,
            )
        )
