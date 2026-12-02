"""Real-time voice session controller: barge-in, silence/max-call timers, latency & cost."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from dani_voice.core.orchestrator import TextConversationOrchestrator, TurnOutput
from dani_voice.models.call import LatencyMetrics
from dani_voice.providers.base import STTProvider, TTSProvider
from dani_voice.utils.audio import audio_duration_seconds
from dani_voice.utils.logger import get_logger

logger = get_logger("dani_voice.voice.session")

# In-memory cache of synthesized greeting/silence prompts keyed by (provider, sample_rate, text).
_AUDIO_CACHE: dict[tuple[str, int, str], bytes] = {}


@dataclass
class VoiceTurnLatency:
    """End-of-user-speech to first-TTS-audio-byte timing for one spoken turn."""

    turn_index: int
    end_to_first_audio_ms: float
    stt_ms: float
    llm_ms: float
    tts_first_byte_ms: float


@dataclass
class LatencySummary:
    """Aggregate end-of-speech -> first-TTS-byte latency statistics across a call."""

    turn_count: int
    avg_ms: float
    p95_ms: float
    worst_ms: float
    per_turn: list[VoiceTurnLatency] = field(default_factory=list)


class VoiceSessionController:
    """Coordinates VAD speech events, streaming STT/LLM/TTS, barge-in, silence & timeout."""

    def __init__(
        self,
        *,
        orchestrator: TextConversationOrchestrator,
        stt_provider: STTProvider,
        tts_provider: TTSProvider,
        on_audio_out: Callable[[bytes], Awaitable[None]],
        on_interrupt: Callable[[], Awaitable[None]],
        on_call_ended: Callable[[str], Awaitable[None]],
        sample_rate: int = 16000,
        silence_prompt_seconds: float = 6.0,
        silence_hangup_seconds: float = 12.0,
        max_call_seconds: int = 180,
        echo_gate: bool = False,
    ) -> None:
        self.orchestrator = orchestrator
        self.stt = stt_provider
        self.tts = tts_provider
        self._on_audio_out = on_audio_out
        self._on_interrupt = on_interrupt
        self._on_call_ended = on_call_ended
        self.sample_rate = sample_rate
        self.silence_prompt_seconds = silence_prompt_seconds
        self.silence_hangup_seconds = silence_hangup_seconds
        self.max_call_seconds = max_call_seconds
        self.echo_gate = echo_gate

        # Keep ~300 ms pre-roll of 16-bit mono PCM audio before VAD confirms speech start.
        preroll_bytes = int(sample_rate * 2 * 0.3)
        self._preroll: deque[bytes] = deque(maxlen=max(1, preroll_bytes // 640))
        self._utterance_buf = bytearray()

        self.user_speaking = False
        self.bot_speaking = False
        self.ended = False

        self._last_activity_monotonic = time.monotonic()
        self._bot_stopped_monotonic = 0.0
        self._playback_until_monotonic = 0.0
        self._silence_prompted = False
        self._listening_announced = False
        self._active_turn_task: asyncio.Task[None] | None = None
        self._watchdog_task: asyncio.Task[None] | None = None
        self._max_call_task: asyncio.Task[None] | None = None
        self._turn_counter = 0
        self._latencies: list[VoiceTurnLatency] = []
        self._total_stt_tts_cost_usd = 0.0

        # Update audit log provider names for STT & TTS as well as LLM.
        self.orchestrator.audit_log.providers.update(
            {
                "stt": stt_provider.provider_name,
                "tts": tts_provider.provider_name,
            }
        )

    async def start(self) -> None:
        """Start timers, warm/use cached greeting audio, and play opening disclosure."""
        self._last_activity_monotonic = time.monotonic()
        self._watchdog_task = asyncio.create_task(self._silence_watchdog())
        self._max_call_task = asyncio.create_task(self._max_call_timer())

        opening = self.orchestrator.start_call()
        logger.info("Riya: %s", opening.reply_text)
        await self._play_cached_phrase(opening.reply_text, language="hinglish")
        self._announce_listening_after_playback()

    async def stop(self) -> Path:
        """Cancel background tasks and write the masked call audit log."""
        self.ended = True
        for task in (self._active_turn_task, self._watchdog_task, self._max_call_task):
            if task and not task.done():
                task.cancel()
        return self.orchestrator.finalize_call()

    def _is_playback_active(self) -> bool:
        return self.bot_speaking or time.monotonic() < self._playback_until_monotonic

    def _is_echo_gated(self) -> bool:
        if not self.echo_gate:
            return False
        if self._is_playback_active():
            return True
        return (time.monotonic() - self._bot_stopped_monotonic) < 0.45

    async def on_audio_chunk(self, pcm_bytes: bytes) -> None:
        """Buffer incoming microphone PCM16 bytes."""
        if self.ended or not pcm_bytes or self._is_echo_gated():
            return
        if self.user_speaking:
            self._utterance_buf.extend(pcm_bytes)
        else:
            self._preroll.append(pcm_bytes)

    def _announce_listening_after_playback(self) -> None:
        self._listening_announced = False

    async def on_speech_active(self) -> None:
        """Recover speech capture if user kept speaking past echo-gate playback tail."""
        if self.ended or self.user_speaking or self._is_echo_gated():
            return
        await self.on_speech_started()

    async def on_speech_started(self) -> None:
        """Handle VAD speech start: cancel active TTS immediately (barge-in) and record."""
        if self.ended or self._is_echo_gated():
            return
        self.user_speaking = True
        self._silence_prompted = False
        self._last_activity_monotonic = time.monotonic()

        self._utterance_buf.clear()
        for pre in self._preroll:
            self._utterance_buf.extend(pre)

        if self._is_playback_active() or (
            self._active_turn_task and not self._active_turn_task.done()
        ):
            logger.info("Caller barge-in detected; interrupting bot playback.")
            if self._active_turn_task and not self._active_turn_task.done():
                self._active_turn_task.cancel()
            self.bot_speaking = False
            self._playback_until_monotonic = 0.0
            await self._on_interrupt()

    async def on_speech_stopped(self) -> None:
        """Finalize captured utterance and launch async STT -> LLM -> TTS response turn."""
        if self.ended or not self.user_speaking:
            return
        self.user_speaking = False
        self._last_activity_monotonic = time.monotonic()
        end_of_speech_ts = time.perf_counter()

        audio_bytes = bytes(self._utterance_buf)
        self._utterance_buf.clear()

        if audio_duration_seconds(audio_bytes, sample_rate=self.sample_rate) < 0.15:
            return

        if self._active_turn_task and not self._active_turn_task.done():
            self._active_turn_task.cancel()

        self._active_turn_task = asyncio.create_task(
            self._process_utterance(audio_bytes, end_of_speech_ts)
        )

    async def _process_utterance(self, audio_bytes: bytes, end_of_speech_ts: float) -> None:
        """Run STT -> streaming LLM -> streaming TTS with per-turn latency & fallback."""
        try:
            stt_res = await self.stt.transcribe(
                audio_bytes,
                sample_rate=self.sample_rate,
                language_hints=["unknown"],
            )
            self._total_stt_tts_cost_usd += stt_res.estimated_cost_usd
            self.orchestrator.audit_log.providers["stt"] = self.stt.provider_name

            transcript = stt_res.text.strip()
            if not transcript:
                logger.debug("Empty STT transcript; ignoring background noise.")
                return

            logger.info("You (%s, %.0f ms): %s", stt_res.detected_language, stt_res.latency_ms, transcript)

            first_tts_byte_ts: float | None = None
            tts_first_ms = 0.0
            tts_lock = asyncio.Lock()

            async def speak_clause(clause: str) -> None:
                nonlocal first_tts_byte_ts, tts_first_ms
                async with tts_lock:
                    if self.ended or self.user_speaking:
                        return
                    self.bot_speaking = True
                    try:
                        async for tts_chunk in self.tts.stream_synthesize(
                            clause,
                            language=self.orchestrator.state_machine.language,
                            sample_rate=self.sample_rate,
                        ):
                            if self.ended or self.user_speaking:
                                break
                            if first_tts_byte_ts is None:
                                first_tts_byte_ts = time.perf_counter()
                                tts_first_ms = tts_chunk.latency_ms
                            self._total_stt_tts_cost_usd += tts_chunk.estimated_cost_usd
                            self.orchestrator.audit_log.providers["tts"] = self.tts.provider_name
                            await self._emit_audio_chunks(tts_chunk.audio_bytes)
                    finally:
                        self.bot_speaking = False
                        self._bot_stopped_monotonic = max(
                            self._playback_until_monotonic, time.monotonic()
                        )
                        self._last_activity_monotonic = self._bot_stopped_monotonic

            turn_out: TurnOutput = await self.orchestrator.handle_user_message(
                transcript,
                on_clause=speak_clause,
            )
            for tc in turn_out.tool_calls:
                logger.info("Tool %s(%s) -> %s", tc.name, tc.arguments, tc.result)
            logger.info(
                "Riya [%s | %s]: %s",
                turn_out.state.value,
                turn_out.lead_score,
                turn_out.reply_text,
            )

            self._turn_counter += 1
            total_e2e_ms = (
                round((first_tts_byte_ts - end_of_speech_ts) * 1000, 2)
                if first_tts_byte_ts is not None
                else round((time.perf_counter() - end_of_speech_ts) * 1000, 2)
            )
            self._latencies.append(
                VoiceTurnLatency(
                    turn_index=self._turn_counter,
                    end_to_first_audio_ms=total_e2e_ms,
                    stt_ms=stt_res.latency_ms,
                    llm_ms=turn_out.llm_ms,
                    tts_first_byte_ms=tts_first_ms,
                )
            )

            # Enrich latest agent TurnRecord with full voice stage latencies & STT/TTS cost.
            if self.orchestrator.audit_log.turns:
                last_turn = self.orchestrator.audit_log.turns[-1]
                if last_turn.speaker == "agent":
                    last_turn.latency_ms = LatencyMetrics(
                        stt_ms=stt_res.latency_ms,
                        llm_ms=turn_out.llm_ms,
                        tts_ms=tts_first_ms,
                        total_ms=total_e2e_ms,
                    )
                    last_turn.estimated_cost_usd = round(
                        last_turn.estimated_cost_usd + self._pop_turn_audio_cost(), 6
                    )

            if turn_out.ended and not self.ended:
                await self._end_gracefully("conversation_completed")
            elif not self.ended:
                self._announce_listening_after_playback()

        except asyncio.CancelledError:
            self.bot_speaking = False
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error("Mid-call pipeline failure (%s): %s", type(exc).__name__, exc)
            await self._handle_provider_failure()

    def _pop_turn_audio_cost(self) -> float:
        cost = self._total_stt_tts_cost_usd
        self._total_stt_tts_cost_usd = 0.0
        return cost

    async def _play_cached_phrase(self, text: str, *, language: str = "hinglish") -> None:
        """Synthesize and cache opening/silence prompts so repeated playback has ~0 ms TTS wait."""
        if self.ended or self.user_speaking:
            return
        self.bot_speaking = True
        try:
            cache_key = (self.tts.provider_name, self.sample_rate, text)
            pcm_bytes = _AUDIO_CACHE.get(cache_key)
            if pcm_bytes is None:
                lang_arg = language if language in {"hi", "en", "hinglish"} else "hinglish"
                tts_res = await self.tts.synthesize(
                    text,
                    language=lang_arg,  # type: ignore[arg-type]
                    sample_rate=self.sample_rate,
                )
                pcm_bytes = tts_res.audio_bytes
                _AUDIO_CACHE[cache_key] = pcm_bytes
                self._total_stt_tts_cost_usd += tts_res.estimated_cost_usd

            if self.ended or self.user_speaking:
                return
            await self._emit_audio_chunks(pcm_bytes)
        finally:
            self.bot_speaking = False
            self._bot_stopped_monotonic = max(self._playback_until_monotonic, time.monotonic())
            self._last_activity_monotonic = self._bot_stopped_monotonic

    async def _emit_audio_chunks(self, pcm_bytes: bytes) -> None:
        """Emit 40 ms PCM16 frames and track speaker playback window for echo/silence gating."""
        if not pcm_bytes:
            return
        dur = audio_duration_seconds(pcm_bytes, sample_rate=self.sample_rate)
        self._playback_until_monotonic = max(self._playback_until_monotonic, time.monotonic()) + dur
        chunk_bytes = max(640, int(self.sample_rate * 2 * 0.04))
        for offset in range(0, len(pcm_bytes), chunk_bytes):
            if self.ended or self.user_speaking:
                break
            await self._on_audio_out(pcm_bytes[offset : offset + chunk_bytes])
            await asyncio.sleep(0)

    async def _silence_watchdog(self) -> None:
        """Prompt at 6s silence ("Hello, are you there?"), then hang up politely at 12s."""
        try:
            while not self.ended:
                await asyncio.sleep(0.25)
                if self.user_speaking or self._is_playback_active():
                    self._last_activity_monotonic = time.monotonic()
                    continue
                if self._active_turn_task and not self._active_turn_task.done():
                    continue
                if not self._listening_announced and not self._is_echo_gated():
                    self._listening_announced = True
                    logger.info("Listening... (speak now)")

                idle_secs = time.monotonic() - self._last_activity_monotonic
                if not self._silence_prompted and idle_secs >= self.silence_prompt_seconds:
                    self._silence_prompted = True
                    logger.info("Caller silent for %.1fs; sending check-in prompt.", idle_secs)
                    try:
                        # Keep same hi-IN voice profile as opening so voice timbre never shifts.
                        await self._play_cached_phrase(
                            "Hello, are you there?",
                            language=self.orchestrator.state_machine.language,
                        )
                        self._announce_listening_after_playback()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Silence prompt TTS failed: %s", exc)
                elif self._silence_prompted and idle_secs >= self.silence_hangup_seconds:
                    logger.info("Caller unresponsive for %.1fs; ending call politely.", idle_secs)
                    if self._active_turn_task and not self._active_turn_task.done():
                        self._active_turn_task.cancel()
                    self.orchestrator.state_machine.apply_tool_call(
                        "end_call", {"reason": "silence_timeout"}
                    )
                    try:
                        await self._play_cached_phrase(
                            "Aapki awaaz nahi aa rahi hai, main yeh call end kar rahi hoon. Dhanyavaad!",
                            language="hinglish",
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Silence hangup TTS failed: %s", exc)
                    await self._end_gracefully("silence_timeout")
                    break
        except asyncio.CancelledError:
            return

    async def _max_call_timer(self) -> None:
        """Enforce hard call duration cap from `MAX_CALL_SECONDS`."""
        try:
            await asyncio.sleep(self.max_call_seconds)
            if self.ended:
                return
            logger.info("MAX_CALL_SECONDS (%ds) reached; ending call politely.", self.max_call_seconds)
            if self._active_turn_task and not self._active_turn_task.done():
                self._active_turn_task.cancel()
            self.bot_speaking = False
            await self._on_interrupt()
            self.orchestrator.state_machine.apply_tool_call(
                "handover_to_human", {"reason": "max_call_duration_reached"}
            )
            self.orchestrator.state_machine.apply_tool_call(
                "end_call", {"reason": "max_call_seconds"}
            )
            try:
                await self._play_cached_phrase(
                    "Hamara call time poora ho gaya hai, hamare sales manager aapse jaldi sampark karenge. Dhanyavaad!",
                    language="hinglish",
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Max-call closing TTS failed: %s", exc)
            await self._end_gracefully("max_call_seconds")
        except asyncio.CancelledError:
            return

    async def _handle_provider_failure(self) -> None:
        """Fail safely if primary and fallback providers both error mid-call."""
        self.orchestrator.state_machine.apply_tool_call(
            "handover_to_human", {"reason": "provider_error_fallback"}
        )
        self.orchestrator.state_machine.apply_tool_call(
            "end_call", {"reason": "provider_error"}
        )
        try:
            await self._play_cached_phrase(
                "Maaf kijiye, abhi technical issue aa raha hai. Hamare sales manager aapko jaldi call karenge.",
                language="hinglish",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Fallback closing TTS failed: %s", exc)
        await self._end_gracefully("provider_error")

    async def _end_gracefully(self, reason: str) -> None:
        if self.ended:
            return
        self.ended = True
        await self._on_call_ended(reason)

    def latency_summary(self) -> LatencySummary:
        """Compute avg, p95, and worst end-of-speech -> first-TTS-byte latency (ms)."""
        if not self._latencies:
            return LatencySummary(turn_count=0, avg_ms=0.0, p95_ms=0.0, worst_ms=0.0)
        values = sorted(item.end_to_first_audio_ms for item in self._latencies)
        n = len(values)
        p95_idx = min(n - 1, max(0, int(0.95 * (n - 1))))
        return LatencySummary(
            turn_count=n,
            avg_ms=round(sum(values) / n, 2),
            p95_ms=round(values[p95_idx], 2),
            worst_ms=round(values[-1], 2),
            per_turn=list(self._latencies),
        )
