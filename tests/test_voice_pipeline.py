"""Unit tests for voice pipeline: barge-in interruption, silence, timeout, fallback & stats."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.core.knowledge_base import KnowledgeBase
from dani_voice.core.orchestrator import TextConversationOrchestrator
from dani_voice.models.lead import Lead, LeadContact, LeadSource
from dani_voice.providers.base import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMStreamEvent,
    STTProvider,
    STTResult,
    TTSProvider,
    TTSResult,
)
from dani_voice.providers.factory import FallbackSTTProvider, FallbackTTSProvider
from dani_voice.providers.llm.mock import MockLLMProvider
from dani_voice.providers.stt.mock import MockSTTProvider
from dani_voice.providers.tts.mock import MockTTSProvider
from dani_voice.utils.audio import generate_silence_or_tone_pcm16
from dani_voice.voice.session import _AUDIO_CACHE, VoiceSessionController


def _make_lead() -> Lead:
    now = datetime.now(UTC)
    return Lead(
        lead_id="lead_voice_test",
        created_at=now,
        updated_at=now,
        contact=LeadContact(
            full_name="Lead",
            phone_e164="+919876543210",
            phone_masked="+91-98XXXXXX10",
        ),
        source=LeadSource(channel="voice_test"),
    )


class _SlowTTSProvider(TTSProvider):
    provider_name = "slow_mock"

    async def synthesize(
        self,
        text: str,
        language: Literal["hi", "en", "hinglish"] = "hinglish",
        voice_id: str | None = None,
        sample_rate: int = 16000,
    ) -> TTSResult:
        return TTSResult(
            audio_bytes=generate_silence_or_tone_pcm16(0.5, sample_rate=sample_rate),
            sample_rate=sample_rate,
            char_count=len(text),
            latency_ms=5.0,
        )

    async def stream_synthesize(
        self,
        text: str,
        language: Literal["hi", "en", "hinglish"] = "hinglish",
        voice_id: str | None = None,
        sample_rate: int = 16000,
    ) -> AsyncIterator[TTSResult]:
        for _ in range(5):
            await asyncio.sleep(0.05)
            yield TTSResult(
                audio_bytes=generate_silence_or_tone_pcm16(0.2, sample_rate=sample_rate),
                sample_rate=sample_rate,
                char_count=len(text),
                latency_ms=5.0,
            )

    async def health_check(self) -> tuple[bool, str]:
        return True, "ok"


class _FailingSTTProvider(STTProvider):
    provider_name = "broken_stt"

    async def transcribe(
        self,
        audio_bytes: bytes,
        sample_rate: int = 8000,
        language_hints: list[str] | None = None,
    ) -> STTResult:
        raise RuntimeError("primary STT offline")

    async def health_check(self) -> tuple[bool, str]:
        return False, "offline"


class _FailingTTSProvider(TTSProvider):
    provider_name = "broken_tts"

    async def synthesize(
        self,
        text: str,
        language: Literal["hi", "en", "hinglish"] = "hinglish",
        voice_id: str | None = None,
        sample_rate: int = 8000,
    ) -> TTSResult:
        raise RuntimeError("primary TTS offline")

    async def health_check(self) -> tuple[bool, str]:
        return False, "offline"


class _StreamingMockLLM(LLMProvider):
    provider_name = "stream_mock"

    async def generate_turn(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(reply_text="Dhanyavaad! Aapka naam kya hai?", latency_ms=10.0)

    async def stream_generate_turn(self, request: LLMRequest) -> AsyncIterator[LLMStreamEvent]:
        for delta in ("Dhanyavaad! ", "Aapka ", "naam kya hai?"):
            yield LLMStreamEvent(text_delta=delta)
        yield LLMStreamEvent(
            done_response=LLMResponse(
                reply_text="Dhanyavaad! Aapka naam kya hai?",
                latency_ms=12.0,
                estimated_cost_usd=0.0001,
            )
        )

    async def health_check(self) -> tuple[bool, str]:
        return True, "ok"


class VoicePipelineTests(unittest.IsolatedAsyncioTestCase):
    """Verify barge-in interruption, silence prompts, call timeout, fallback, and metrics."""

    def setUp(self) -> None:
        _AUDIO_CACHE.clear()

    async def test_barge_in_cancels_tts_and_triggers_interrupt(self) -> None:
        audio_out: list[bytes] = []
        interrupts = 0
        ended_reasons: list[str] = []

        async def on_audio(chunk: bytes) -> None:
            audio_out.append(chunk)

        async def on_interrupt() -> None:
            nonlocal interrupts
            interrupts += 1

        async def on_end(reason: str) -> None:
            ended_reasons.append(reason)

        orch = TextConversationOrchestrator(
            llm_provider=MockLLMProvider(),
            lead=_make_lead(),
            knowledge_base=KnowledgeBase.load(),
        )
        ctrl = VoiceSessionController(
            orchestrator=orch,
            stt_provider=MockSTTProvider(["Haan boliye"]),
            tts_provider=_SlowTTSProvider(),
            on_audio_out=on_audio,
            on_interrupt=on_interrupt,
            on_call_ended=on_end,
            sample_rate=16000,
            silence_prompt_seconds=10.0,
            silence_hangup_seconds=20.0,
            max_call_seconds=60,
        )

        await ctrl.start()
        # Simulate user speaking, then stopping to trigger slow TTS stream.
        await ctrl.on_speech_started()
        await ctrl.on_audio_chunk(generate_silence_or_tone_pcm16(0.3, sample_rate=16000, freq_hz=440))
        await ctrl.on_speech_stopped()

        # Wait until TTS begins speaking, then interrupt immediately.
        for _ in range(40):
            if ctrl.bot_speaking:
                break
            await asyncio.sleep(0.02)
        self.assertTrue(ctrl.bot_speaking)

        await ctrl.on_speech_started()
        await asyncio.sleep(0.05)

        self.assertGreaterEqual(interrupts, 1)
        self.assertFalse(ctrl.bot_speaking)
        self.assertEqual(ended_reasons, [])
        await ctrl.stop()

    async def test_silence_prompts_then_ends_call_politely(self) -> None:
        ended_reasons: list[str] = []
        mock_tts = MockTTSProvider(duration_sec=0.05)

        async def on_audio(_chunk: bytes) -> None:
            return None

        async def on_interrupt() -> None:
            return None

        async def on_end(reason: str) -> None:
            ended_reasons.append(reason)

        orch = TextConversationOrchestrator(
            llm_provider=MockLLMProvider(),
            lead=_make_lead(),
            knowledge_base=KnowledgeBase.load(),
        )
        ctrl = VoiceSessionController(
            orchestrator=orch,
            stt_provider=MockSTTProvider(),
            tts_provider=mock_tts,
            on_audio_out=on_audio,
            on_interrupt=on_interrupt,
            on_call_ended=on_end,
            sample_rate=8000,
            silence_prompt_seconds=0.15,
            silence_hangup_seconds=0.35,
            max_call_seconds=30,
        )

        await ctrl.start()
        for _ in range(30):
            if ended_reasons:
                break
            await asyncio.sleep(0.05)

        self.assertEqual(ended_reasons, ["silence_timeout"])
        spoken_texts = [text for text, _rate in mock_tts.calls]
        self.assertIn("Hello, are you there?", spoken_texts)
        self.assertTrue(any("call end" in t.lower() for t in spoken_texts))
        self.assertTrue(orch.state_machine.ended)
        with tempfile.TemporaryDirectory() as tmp:
            path = orch.finalize_call(logs_dir=tmp)
            self.assertTrue(path.is_file())

    async def test_max_call_seconds_hard_cap_ends_call(self) -> None:
        ended_reasons: list[str] = []

        async def on_audio(_chunk: bytes) -> None:
            return None

        async def on_interrupt() -> None:
            return None

        async def on_end(reason: str) -> None:
            ended_reasons.append(reason)

        orch = TextConversationOrchestrator(
            llm_provider=MockLLMProvider(),
            lead=_make_lead(),
            knowledge_base=KnowledgeBase.load(),
        )
        ctrl = VoiceSessionController(
            orchestrator=orch,
            stt_provider=MockSTTProvider(),
            tts_provider=MockTTSProvider(duration_sec=0.05),
            on_audio_out=on_audio,
            on_interrupt=on_interrupt,
            on_call_ended=on_end,
            sample_rate=16000,
            silence_prompt_seconds=10.0,
            silence_hangup_seconds=20.0,
            max_call_seconds=0.15,  # type: ignore[arg-type]
        )

        await ctrl.start()
        for _ in range(30):
            if ended_reasons:
                break
            await asyncio.sleep(0.05)

        self.assertEqual(ended_reasons, ["max_call_seconds"])
        self.assertEqual(orch.state_machine.end_reason, "max_call_seconds")
        await ctrl.stop()

    async def test_fallback_providers_and_graceful_failure(self) -> None:
        fb_stt = FallbackSTTProvider(_FailingSTTProvider(), MockSTTProvider(["Namaste"]))
        stt_res = await fb_stt.transcribe(b"\x00\x00" * 100, sample_rate=8000)
        self.assertEqual(stt_res.text, "Namaste")
        self.assertEqual(fb_stt.provider_name, "mock")

        fb_tts = FallbackTTSProvider(_FailingTTSProvider(), MockTTSProvider(duration_sec=0.1))
        tts_res = await fb_tts.synthesize("Hello", sample_rate=8000)
        self.assertGreater(len(tts_res.audio_bytes), 0)
        self.assertEqual(fb_tts.provider_name, "mock")

        # Now verify controller does not crash when primary fails with NO fallback.
        ended_reasons: list[str] = []

        async def on_audio(_c: bytes) -> None:
            return None

        async def on_interrupt() -> None:
            return None

        async def on_end(reason: str) -> None:
            ended_reasons.append(reason)

        orch = TextConversationOrchestrator(
            llm_provider=MockLLMProvider(),
            lead=_make_lead(),
            knowledge_base=KnowledgeBase.load(),
        )
        ctrl = VoiceSessionController(
            orchestrator=orch,
            stt_provider=_FailingSTTProvider(),
            tts_provider=MockTTSProvider(duration_sec=0.05),
            on_audio_out=on_audio,
            on_interrupt=on_interrupt,
            on_call_ended=on_end,
            sample_rate=16000,
            silence_prompt_seconds=10.0,
            silence_hangup_seconds=20.0,
            max_call_seconds=30,
        )
        await ctrl.start()
        await ctrl.on_speech_started()
        await ctrl.on_audio_chunk(generate_silence_or_tone_pcm16(0.3, sample_rate=16000))
        await ctrl.on_speech_stopped()

        for _ in range(30):
            if ended_reasons:
                break
            await asyncio.sleep(0.02)

        self.assertEqual(ended_reasons, ["provider_error"])
        await ctrl.stop()

    async def test_clause_streaming_and_latency_summary_and_greeting_cache(self) -> None:
        clauses: list[str] = []

        async def capture_clause(clause: str) -> None:
            clauses.append(clause)

        orch = TextConversationOrchestrator(
            llm_provider=_StreamingMockLLM(),
            lead=_make_lead(),
            knowledge_base=KnowledgeBase.load(),
        )
        orch.start_call()
        turn = await orch.handle_user_message("Haan boliye", on_clause=capture_clause)
        # Tiny 1-word opener ("Dhanyavaad!") merges with next sentence for natural TTS phrasing.
        self.assertEqual(clauses, ["Dhanyavaad! Aapka naam kya hai?"])
        self.assertEqual(turn.reply_text, "Dhanyavaad! Aapka naam kya hai?")

        # Verify greeting audio is cached across two VoiceSessionController starts.
        mock_tts = MockTTSProvider(duration_sec=0.05)

        async def noop_audio(_c: bytes) -> None:
            return None

        async def noop_int() -> None:
            return None

        async def noop_end(_r: str) -> None:
            return None

        for _ in range(2):
            c = VoiceSessionController(
                orchestrator=TextConversationOrchestrator(
                    llm_provider=MockLLMProvider(),
                    lead=_make_lead(),
                    knowledge_base=KnowledgeBase.load(),
                ),
                stt_provider=MockSTTProvider(["Haan boliye"]),
                tts_provider=mock_tts,
                on_audio_out=noop_audio,
                on_interrupt=noop_int,
                on_call_ended=noop_end,
                sample_rate=16000,
            )
            await c.start()
            await c.on_speech_started()
            await c.on_audio_chunk(generate_silence_or_tone_pcm16(0.3, sample_rate=16000))
            await c.on_speech_stopped()
            await asyncio.sleep(0.08)
            summary = c.latency_summary()
            self.assertEqual(summary.turn_count, 1)
            self.assertGreater(summary.avg_ms, 0.0)
            self.assertEqual(summary.worst_ms, summary.p95_ms)
            await c.stop()

        # Greeting phrase synthesized only ONCE for both starts thanks to _AUDIO_CACHE.
        greeting_calls = [text for text, _ in mock_tts.calls if "automated assistant" in text]
        self.assertEqual(len(greeting_calls), 1)

    async def test_echo_gate_suppresses_speech_start_while_bot_speaking(self) -> None:
        interrupts = 0

        async def on_audio(_c: bytes) -> None:
            return None

        async def on_interrupt() -> None:
            nonlocal interrupts
            interrupts += 1

        async def on_end(_r: str) -> None:
            return None

        orch = TextConversationOrchestrator(
            llm_provider=MockLLMProvider(),
            lead=_make_lead(),
            knowledge_base=KnowledgeBase.load(),
        )
        ctrl = VoiceSessionController(
            orchestrator=orch,
            stt_provider=MockSTTProvider(),
            tts_provider=MockTTSProvider(),
            on_audio_out=on_audio,
            on_interrupt=on_interrupt,
            on_call_ended=on_end,
            echo_gate=True,
        )
        ctrl.bot_speaking = True
        await ctrl.on_speech_started()
        self.assertEqual(interrupts, 0)
        self.assertFalse(ctrl.user_speaking)

        # Simulate playback ending while caller continues speaking (UserSpeakingFrame recovery).
        ctrl.bot_speaking = False
        ctrl._playback_until_monotonic = 0.0
        ctrl._bot_stopped_monotonic = 0.0
        await ctrl.on_speech_active()
        self.assertTrue(ctrl.user_speaking)
        await ctrl.stop()


if __name__ == "__main__":
    unittest.main()
