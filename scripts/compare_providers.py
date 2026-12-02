"""Benchmark configured STT and TTS providers across 10 Hindi/Hinglish/English/budget phrases.

Saves synthesized TTS `.wav` files under `data/tts_samples/<provider>/` and prints
comparison tables for transcription accuracy (WER), latency, and estimated cost.

Usage:
    python scripts/compare_providers.py
    python scripts/compare_providers.py --sample-rate 8000
    python scripts/compare_providers.py --mock
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.config import ConfigurationError, Settings, load_settings
from dani_voice.providers.base import STTProvider, TTSProvider
from dani_voice.providers.factory import _instantiate_stt, _instantiate_tts
from dani_voice.utils.audio import pcm16_to_wav_bytes

TEST_SENTENCES: list[tuple[str, str, str]] = [
    ("01_opening_hinglish", "hinglish", "Namaste, main Dani Enterprises Greater Noida se bol rahi hoon."),
    ("02_location_ek_murti", "hinglish", "Mujhe Sector 16 Ek Murti ke paas 3BHK flat dekhna hai."),
    ("03_budget_pachaas_lakh", "hinglish", "Mera budget lagbhag pachaas lakh se saath lakh tak hai."),
    ("04_budget_crore", "hinglish", "Agar achha plot mile toh 1.2 crore tak dekh sakte hain."),
    ("05_timeline_hindi", "hi", "हम अगले दो महीने में घर खरीदने की योजना बना रहे हैं।"),
    ("06_home_loan_hinglish", "hinglish", "Haan, humein purchase ke liye home loan chahiye hoga."),
    ("07_english_visit", "en", "Please schedule our site visit for this Sunday at 11 AM."),
    ("08_price_objection", "hinglish", "Exact price aur RERA details WhatsApp par bhej dijiye."),
    ("09_family_hindi", "hi", "मैं अपनी पत्नी से पूछकर कल शाम को बताऊंगा।"),
    ("10_not_interested", "en", "Sorry, I am not interested right now, please do not call again."),
]


_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")


def _has_script_mismatch(reference: str, hypothesis: str) -> bool:
    ref_dev = bool(_DEVANAGARI_RE.search(reference))
    hyp_dev = bool(_DEVANAGARI_RE.search(hypothesis))
    return ref_dev != hyp_dev


def _word_error_rate(reference: str, hypothesis: str) -> float:
    ref_words = re.findall(r"\w+", reference.lower())
    hyp_words = re.findall(r"\w+", hypothesis.lower())
    if not ref_words:
        return 0.0
    m, n = len(ref_words), len(hyp_words)
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m + 1):
        dp[i][0] = i
    for j in range(n + 1):
        dp[0][j] = j
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            cost = 0 if ref_words[i - 1] == hyp_words[j - 1] else 1
            dp[i][j] = min(dp[i - 1][j] + 1, dp[i][j - 1] + 1, dp[i - 1][j - 1] + cost)
    return round((dp[m][n] / m) * 100.0, 1)


def _discover_providers(
    settings: Settings,
    *,
    force_mock: bool,
) -> tuple[list[STTProvider], list[TTSProvider]]:
    if force_mock:
        stt_mock = _instantiate_stt("mock", settings)
        tts_mock = _instantiate_tts("mock", settings)
        return ([stt_mock] if stt_mock else []), ([tts_mock] if tts_mock else [])

    stt_list: list[STTProvider] = []
    tts_list: list[TTSProvider] = []
    for name in ("sarvam", "google", "nvidia_nim"):
        if name == "nvidia_nim" and not settings.nvidia_asr_url.strip():
            continue
        stt = _instantiate_stt(name, settings)
        if stt is not None:
            stt_list.append(stt)

    for name in ("sarvam", "google", "nvidia_nim"):
        if name == "nvidia_nim" and not settings.nvidia_tts_url.strip():
            continue
        tts = _instantiate_tts(name, settings)
        if tts is not None:
            tts_list.append(tts)

    return stt_list, tts_list


async def run_comparison(*, sample_rate: int, force_mock: bool) -> int:
    """Synthesize samples with each configured TTS, then transcribe with each configured STT."""
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"[FAIL] Configuration validation:\n{exc}", file=sys.stderr)
        return 1

    stt_providers, tts_providers = _discover_providers(settings, force_mock=force_mock)
    if not tts_providers:
        print("[FAIL] No TTS providers configured to benchmark.", file=sys.stderr)
        return 1

    samples_root = PROJECT_ROOT / "data" / "tts_samples"
    reference_audio: dict[str, bytes] = {}

    print("=" * 88)
    print(
        f"TTS Comparison ({sample_rate} Hz | Sarvam={settings.sarvam_tts_model}/{settings.sarvam_tts_speaker}) "
        "— Audio saved under data/tts_samples/"
    )
    print("=" * 88)
    print(f"{'Provider':<12} | {'OK':<5} | {'Avg Latency':<12} | {'Est Cost ($)':<12} | Sample Folder")
    print("-" * 84)

    for tts in tts_providers:
        out_dir = samples_root / tts.provider_name
        out_dir.mkdir(parents=True, exist_ok=True)
        latencies: list[float] = []
        total_cost = 0.0
        ok_count = 0

        for slug, lang, text in TEST_SENTENCES:
            try:
                res = await tts.synthesize(
                    text,
                    language=lang,  # type: ignore[arg-type]
                    sample_rate=sample_rate,
                )
                wav_bytes = pcm16_to_wav_bytes(res.audio_bytes, sample_rate=res.sample_rate)
                (out_dir / f"{slug}.wav").write_bytes(wav_bytes)
                if slug not in reference_audio:
                    reference_audio[slug] = res.audio_bytes
                latencies.append(res.latency_ms)
                total_cost += res.estimated_cost_usd
                ok_count += 1
            except Exception as exc:  # noqa: BLE001
                print(f"  [WARN] TTS {tts.provider_name} failed on {slug}: {exc}")

        avg_lat = f"{(sum(latencies) / len(latencies)):.1f} ms" if latencies else "N/A"
        print(
            f"{tts.provider_name:<12} | {ok_count}/{len(TEST_SENTENCES):<3} | "
            f"{avg_lat:<12} | ${total_cost:<11.6f} | {out_dir}"
        )

    print("\n" + "=" * 88)
    print(
        f"STT Comparison ({sample_rate} Hz | Sarvam={settings.sarvam_stt_model}/{settings.sarvam_stt_mode}) "
        "— Evaluating on same 10 audio utterances"
    )
    print("=" * 88)
    print(
        f"{'Provider':<12} | {'Phrase ID':<22} | {'WER / Check':<12} | {'Latency':<9} | "
        f"{'Cost ($)':<9} | Transcript"
    )
    print("-" * 88)

    for stt in stt_providers:
        wer_scores: list[float] = []
        lat_scores: list[float] = []
        stt_cost = 0.0
        for slug, lang, expected in TEST_SENTENCES:
            audio = reference_audio.get(slug, b"")
            if not audio:
                continue
            hint = ["en-IN"] if lang == "en" else ["hi-IN"]
            try:
                res = await stt.transcribe(audio, sample_rate=sample_rate, language_hints=hint)
                lat_scores.append(res.latency_ms)
                stt_cost += res.estimated_cost_usd
                if _has_script_mismatch(expected, res.text):
                    wer_col = "MANUAL_CHK"
                else:
                    wer = _word_error_rate(expected, res.text)
                    wer_scores.append(wer)
                    wer_col = f"{wer:.1f}%"
                print(
                    f"{stt.provider_name:<12} | {slug:<22} | {wer_col:<12} | "
                    f"{res.latency_ms:<6.0f} ms | ${res.estimated_cost_usd:<8.6f} | {res.text[:48]}"
                )
            except Exception as exc:  # noqa: BLE001
                print(f"{stt.provider_name:<12} | {slug:<22} | FAIL         | -         | -         | {exc}")

        avg_wer = (
            f"{(sum(wer_scores) / len(wer_scores)):.1f}% ({len(wer_scores)} same-script)"
            if wer_scores
            else "MANUAL_CHK"
        )
        avg_lat = f"{(sum(lat_scores) / len(lat_scores)):.0f} ms" if lat_scores else "N/A"
        print("-" * 88)
        print(
            f"SUMMARY [{stt.provider_name}]: Same-Script Avg WER={avg_wer} | "
            f"Avg Latency={avg_lat} | Total Cost=${stt_cost:.6f}"
        )
        print("-" * 88)

    return 0


def main() -> int:
    """CLI entrypoint for `python scripts/compare_providers.py`."""
    parser = argparse.ArgumentParser(description="Compare configured STT and TTS providers.")
    parser.add_argument(
        "--sample-rate",
        type=int,
        choices=[8000, 16000],
        default=16000,
        help="Sample rate for synthesis and transcription (default: 16000).",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Run offline benchmark with MockSTTProvider and MockTTSProvider.",
    )
    args = parser.parse_args()
    return asyncio.run(run_comparison(sample_rate=args.sample_rate, force_mock=args.mock))


if __name__ == "__main__":
    raise SystemExit(main())
