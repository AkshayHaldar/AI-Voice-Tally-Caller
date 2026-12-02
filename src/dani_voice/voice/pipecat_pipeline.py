"""Pipecat local mic/speaker pipeline wiring Silero VAD and `VoiceSessionController`."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    CancelFrame,
    EndFrame,
    Frame,
    InputAudioRawFrame,
    OutputAudioRawFrame,
    StartFrame,
    UserSpeakingFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.transports.local.audio import LocalAudioTransport, LocalAudioTransportParams
from pipecat.workers.runner import WorkerRunner

from dani_voice.core.orchestrator import TextConversationOrchestrator
from dani_voice.providers.base import STTProvider, TTSProvider
from dani_voice.utils.logger import get_logger
from dani_voice.voice.session import LatencySummary, VoiceSessionController

logger = get_logger("dani_voice.voice.pipecat")


class DaniVoiceProcessor(FrameProcessor):
    """Bridges Pipecat VAD/Audio frames with `VoiceSessionController`."""

    def __init__(
        self,
        *,
        orchestrator: TextConversationOrchestrator,
        stt_provider: STTProvider,
        tts_provider: TTSProvider,
        sample_rate: int = 16000,
        silence_prompt_seconds: float = 6.0,
        silence_hangup_seconds: float = 12.0,
        max_call_seconds: int = 180,
        echo_gate: bool = False,
    ) -> None:
        super().__init__()
        self.sample_rate = sample_rate
        self.controller = VoiceSessionController(
            orchestrator=orchestrator,
            stt_provider=stt_provider,
            tts_provider=tts_provider,
            on_audio_out=self._push_output_audio,
            on_interrupt=self._push_interruption,
            on_call_ended=self._push_end,
            sample_rate=sample_rate,
            silence_prompt_seconds=silence_prompt_seconds,
            silence_hangup_seconds=silence_hangup_seconds,
            max_call_seconds=max_call_seconds,
            echo_gate=echo_gate,
        )
        self.audit_log_path: Path | None = None

    async def _push_output_audio(self, pcm_bytes: bytes) -> None:
        await self.push_frame(
            OutputAudioRawFrame(
                audio=pcm_bytes,
                sample_rate=self.sample_rate,
                num_channels=1,
            ),
            FrameDirection.DOWNSTREAM,
        )

    async def _push_interruption(self) -> None:
        await self.broadcast_interruption()  # type: ignore[no-untyped-call]

    async def _push_end(self, _reason: str) -> None:
        await self.push_frame(EndFrame(), FrameDirection.DOWNSTREAM)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        """Route Start/End/VAD/Audio frames between Pipecat and `VoiceSessionController`."""
        await super().process_frame(frame, direction)

        if isinstance(frame, StartFrame):
            await self.push_frame(frame, direction)
            asyncio.create_task(self.controller.start())
            return

        if isinstance(frame, (EndFrame, CancelFrame)):
            if self.audit_log_path is None:
                self.audit_log_path = await self.controller.stop()
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, VADUserStartedSpeakingFrame):
            await self.controller.on_speech_started()
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, UserSpeakingFrame):
            await self.controller.on_speech_active()
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, VADUserStoppedSpeakingFrame):
            await self.controller.on_speech_stopped()
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, InputAudioRawFrame):
            await self.controller.on_audio_chunk(frame.audio)
            return

        await self.push_frame(frame, direction)


async def run_local_voice_call(
    *,
    orchestrator: TextConversationOrchestrator,
    stt_provider: STTProvider,
    tts_provider: TTSProvider,
    sample_rate: int = 16000,
    silence_prompt_seconds: float = 6.0,
    silence_hangup_seconds: float = 12.0,
    max_call_seconds: int = 180,
    input_device_index: int | None = None,
    output_device_index: int | None = None,
    echo_gate: bool = False,
) -> tuple[LatencySummary, Path]:
    """Run a live laptop Mic -> Silero VAD -> STT -> Brain -> TTS -> Speaker session."""
    resolved_input_idx = (
        input_device_index
        if input_device_index is not None
        else resolve_default_input_device(sample_rate=sample_rate)
    )
    transport = LocalAudioTransport(
        LocalAudioTransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            audio_in_sample_rate=sample_rate,
            audio_out_sample_rate=sample_rate,
            audio_in_channels=1,
            audio_out_channels=1,
            input_device_index=resolved_input_idx,
            output_device_index=output_device_index,
        )
    )

    vad = VADProcessor(
        vad_analyzer=SileroVADAnalyzer(
            params=VADParams(
                confidence=0.65,
                start_secs=0.25,
                stop_secs=0.6,
                min_volume=0.35,
            )
        )
    )

    voice_proc = DaniVoiceProcessor(
        orchestrator=orchestrator,
        stt_provider=stt_provider,
        tts_provider=tts_provider,
        sample_rate=sample_rate,
        silence_prompt_seconds=silence_prompt_seconds,
        silence_hangup_seconds=silence_hangup_seconds,
        max_call_seconds=max_call_seconds,
        echo_gate=echo_gate,
    )

    pipeline = Pipeline([transport.input(), vad, voice_proc, transport.output()])
    task = PipelineTask(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=sample_rate,
            audio_out_sample_rate=sample_rate,
        ),
        idle_timeout_secs=None,
    )
    runner = WorkerRunner(handle_sigint=True)
    await runner.add_workers(task)

    try:
        await runner.run()
    finally:
        log_path = voice_proc.audit_log_path or await voice_proc.controller.stop()

    return voice_proc.controller.latency_summary(), log_path


def resolve_default_input_device(sample_rate: int = 16000) -> int | None:
    """Avoid Windows loopback devices like 'Stereo Mix' when picking default microphone."""
    import pyaudio  # type: ignore[import-untyped]

    pa = pyaudio.PyAudio()
    try:
        try:
            default_info = pa.get_default_input_device_info()
        except OSError:
            default_info = None

        loopback_terms = ("stereo mix", "what u hear", "loopback")
        if default_info is not None:
            default_name = str(default_info.get("name", "")).lower()
            default_idx = int(default_info["index"])
            if not any(term in default_name for term in loopback_terms):
                return default_idx
            logger.warning(
                "Windows default recording device [%d] '%s' is a speaker loopback; "
                "searching for a real microphone...",
                default_idx,
                default_info.get("name"),
            )

        best_idx: int | None = None
        best_rms = -1
        for idx in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(idx)
            if int(info.get("maxInputChannels", 0)) < 1:
                continue
            name = str(info.get("name", ""))
            lowered = name.lower()
            if any(term in lowered for term in loopback_terms):
                continue
            if "mic" not in lowered:
                continue
            try:
                import audioop

                stream = pa.open(
                    format=pyaudio.paInt16,
                    channels=1,
                    rate=sample_rate,
                    input=True,
                    input_device_index=idx,
                    frames_per_buffer=1600,
                )
                rms_vals = [
                    audioop.rms(stream.read(1600, exception_on_overflow=False), 2)
                    for _ in range(3)
                ]
                stream.stop_stream()
                stream.close()
                peak = max(rms_vals)
                if peak > best_rms:
                    best_rms = peak
                    best_idx = idx
            except OSError:
                continue

        if best_idx is not None:
            chosen = pa.get_device_info_by_index(best_idx)
            logger.info(
                "Auto-selected microphone [%d] '%s' (rms=%d).",
                best_idx,
                chosen.get("name"),
                best_rms,
            )
            return best_idx
        return int(default_info["index"]) if default_info is not None else None
    finally:
        pa.terminate()


def list_local_audio_devices() -> list[dict[str, Any]]:
    """Inspect PyAudio input/output devices for Windows mic/speaker troubleshooting."""
    import pyaudio

    pa = pyaudio.PyAudio()
    devices: list[dict[str, Any]] = []
    try:
        for idx in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(idx)
            devices.append(
                {
                    "index": idx,
                    "name": info.get("name"),
                    "max_input_channels": info.get("maxInputChannels"),
                    "max_output_channels": info.get("maxOutputChannels"),
                    "default_sample_rate": info.get("defaultSampleRate"),
                }
            )
    finally:
        pa.terminate()
    return devices
