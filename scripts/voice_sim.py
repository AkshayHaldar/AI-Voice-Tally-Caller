"""Live laptop microphone/speaker voice simulator using Pipecat + Silero VAD.

Usage:
    python scripts/voice_sim.py
    python scripts/voice_sim.py --provider sarvam --sample-rate 16000
    python scripts/voice_sim.py --provider google --sample-rate 8000
    python scripts/voice_sim.py --list-devices
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.config import ConfigurationError, load_settings
from dani_voice.core.knowledge_base import KnowledgeBase
from dani_voice.core.orchestrator import TextConversationOrchestrator
from dani_voice.models.lead import Lead, LeadContact, LeadSource
from dani_voice.providers.factory import (
    build_llm_provider,
    build_stt_provider,
    build_tts_provider,
)
from dani_voice.utils.masking import mask_phone
from dani_voice.voice.pipecat_pipeline import (
    list_local_audio_devices,
    resolve_default_input_device,
    run_local_voice_call,
)


def _build_demo_lead() -> Lead:
    now = datetime.now(UTC)
    raw_phone = "+919876543210"
    return Lead(
        lead_id=f"lead_voice_{now.strftime('%Y%m%d_%H%M%S')}",
        created_at=now,
        updated_at=now,
        contact=LeadContact(
            full_name="Customer",
            phone_e164=raw_phone,
            phone_masked=mask_phone(raw_phone),
            preferred_language="hinglish",
        ),
        source=LeadSource(
            channel="voice_simulator",
            enquiry_project_id="dani_gn_west_sector1",
            campaign="greater_noida_voice_sim",
        ),
    )


async def _run_voice(args: argparse.Namespace) -> int:
    if not args.debug:
        from loguru import logger as pipecat_logger

        pipecat_logger.remove()
        pipecat_logger.add(sys.stderr, level="WARNING")

    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"[FAIL] Configuration validation:\n{exc}", file=sys.stderr)
        return 1

    stt_choice = args.stt_provider or args.provider or settings.stt_provider
    tts_choice = args.tts_provider or args.provider or settings.tts_provider
    sample_rate = args.sample_rate or settings.audio_sample_rate

    try:
        llm = build_llm_provider(settings, force_mock=(stt_choice == "mock" and tts_choice == "mock"))
        stt = build_stt_provider(settings, provider_override=stt_choice)
        tts = build_tts_provider(settings, provider_override=tts_choice)
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] Provider initialization error: {exc}", file=sys.stderr)
        return 1

    kb = KnowledgeBase.load()
    lead = _build_demo_lead()
    orchestrator = TextConversationOrchestrator(
        llm_provider=llm,
        lead=lead,
        knowledge_base=kb,
        manager_name=settings.manager_default_name,
    )

    print("=" * 68)
    print("Dani Enterprises — Live Voice Simulator (Laptop Mic & Speakers)")
    print(f"  STT={stt.provider_name} | LLM={llm.provider_name} | TTS={tts.provider_name}")
    print(
        f"  Sample Rate={sample_rate} Hz | Max Call={settings.max_call_seconds}s | "
        f"EchoGate={'ON' if args.echo_gate else 'OFF'}"
    )
    if not args.echo_gate:
        print("  Tip: Wear headphones (or pass --echo-gate when using laptop speakers).")
    print("  Press Ctrl+C anytime to end the call early.")
    print("=" * 68)

    summary, log_path = await run_local_voice_call(
        orchestrator=orchestrator,
        stt_provider=stt,
        tts_provider=tts,
        sample_rate=sample_rate,
        silence_prompt_seconds=settings.silence_prompt_seconds,
        silence_hangup_seconds=settings.silence_hangup_seconds,
        max_call_seconds=settings.max_call_seconds,
        input_device_index=args.input_device,
        output_device_index=args.output_device,
        echo_gate=args.echo_gate,
    )

    sm = orchestrator.state_machine
    print("\n" + "=" * 68)
    print("Voice Call Summary")
    print(f"  Final State      : {sm.state.value}")
    print(f"  Lead Score       : {sm.current_lead_score()}")
    print(f"  Collected Fields : {json.dumps(sm.collected_fields, ensure_ascii=False)}")
    print(
        f"  Voice Latency ms : turns={summary.turn_count}, "
        f"avg={summary.avg_ms:.1f}, p95={summary.p95_ms:.1f}, worst={summary.worst_ms:.1f}"
    )
    print(f"  Total Cost (USD) : ${orchestrator.audit_log.totals.total_estimated_cost_usd:.6f}")
    print(f"  Audit Log Saved  : {log_path}")
    print("=" * 68)
    return 0


def main() -> int:
    """CLI entrypoint for `python scripts/voice_sim.py`."""
    parser = argparse.ArgumentParser(description="Live mic/speaker voice simulator for Riya.")
    parser.add_argument(
        "--provider",
        choices=["sarvam", "google", "nvidia_nim", "mock"],
        default=None,
        help="Override both STT and TTS provider.",
    )
    parser.add_argument(
        "--stt-provider",
        choices=["sarvam", "google", "nvidia_nim", "mock"],
        default=None,
        help="Override STT provider only.",
    )
    parser.add_argument(
        "--tts-provider",
        choices=["sarvam", "google", "nvidia_nim", "mock"],
        default=None,
        help="Override TTS provider only.",
    )
    parser.add_argument(
        "--sample-rate",
        type=int,
        choices=[8000, 16000],
        default=None,
        help="Audio sample rate in Hz (16000 default, 8000 telephony simulation).",
    )
    parser.add_argument("--input-device", type=int, default=None, help="PyAudio input device index.")
    parser.add_argument("--output-device", type=int, default=None, help="PyAudio output device index.")
    parser.add_argument(
        "--echo-gate",
        action="store_true",
        help="Mute mic during bot speech + 450ms tail (use if testing on speakers without headphones).",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Show verbose Pipecat internal DEBUG logs.",
    )
    parser.add_argument(
        "--list-devices",
        action="store_true",
        help="Print available local audio input/output devices and exit.",
    )
    parser.add_argument(
        "--test-mic",
        action="store_true",
        help="Test live microphone RMS levels across input devices and exit.",
    )
    args = parser.parse_args()

    if args.list_devices:
        for dev in list_local_audio_devices():
            print(
                f"[{dev['index']:>2}] {dev['name']} "
                f"(in={dev['max_input_channels']}, out={dev['max_output_channels']}, "
                f"rate={dev['default_sample_rate']})"
            )
        return 0

    if args.test_mic:
        import audioop

        import pyaudio  # type: ignore[import-untyped]

        rate = args.sample_rate or 16000
        auto_idx = resolve_default_input_device(sample_rate=rate)
        print(f"Auto-resolved mic index for {rate} Hz: {auto_idx}")
        pa = pyaudio.PyAudio()
        try:
            for dev in list_local_audio_devices():
                if int(dev["max_input_channels"]) < 1:
                    continue
                idx = int(dev["index"])
                try:
                    stream = pa.open(
                        format=pyaudio.paInt16,
                        channels=1,
                        rate=rate,
                        input=True,
                        input_device_index=idx,
                        frames_per_buffer=1600,
                    )
                    peaks = [
                        audioop.rms(stream.read(1600, exception_on_overflow=False), 2)
                        for _ in range(5)
                    ]
                    stream.stop_stream()
                    stream.close()
                    print(f"[{idx:>2}] {dev['name']!s:<38} | max_rms={max(peaks)}")
                except OSError as exc:
                    print(f"[{idx:>2}] {dev['name']!s:<38} | ERR: {exc}")
        finally:
            pa.terminate()
        return 0

    try:
        return asyncio.run(_run_voice(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
