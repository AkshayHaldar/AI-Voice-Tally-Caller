"""PCM16 / WAV audio conversion and resampling helpers for 8 kHz and 16 kHz voice pipelines."""

from __future__ import annotations

import audioop
import io
import math
import struct
import wave


def pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    """Wrap raw 16-bit signed little-endian PCM bytes into an in-memory RIFF WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def resample_pcm16(
    pcm_bytes: bytes,
    src_rate: int,
    dst_rate: int,
    channels: int = 1,
) -> bytes:
    """Resample 16-bit signed PCM audio cleanly between sample rates (e.g., 22050/16000 <-> 8000)."""
    if src_rate == dst_rate or not pcm_bytes:
        return pcm_bytes
    converted, _ = audioop.ratecv(pcm_bytes, 2, channels, src_rate, dst_rate, None)
    return converted


def wav_bytes_to_pcm16(
    wav_bytes: bytes,
    *,
    target_sample_rate: int | None = None,
) -> tuple[bytes, int]:
    """Decode WAV bytes into mono 16-bit PCM, optionally resampling to `target_sample_rate`."""
    if not wav_bytes.startswith(b"RIFF"):
        rate = target_sample_rate or 16000
        return wav_bytes, rate

    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        src_rate = wf.getframerate()
        frames = wf.readframes(wf.getnframes())

    if sampwidth != 2:
        frames = audioop.lin2lin(frames, sampwidth, 2)
    if channels == 2:
        frames = audioop.tomono(frames, 2, 0.5, 0.5)

    out_rate = target_sample_rate or src_rate
    if target_sample_rate and src_rate != target_sample_rate:
        frames = resample_pcm16(frames, src_rate, target_sample_rate, channels=1)

    return frames, out_rate


def audio_duration_seconds(pcm_bytes: bytes, sample_rate: int = 16000, channels: int = 1) -> float:
    """Return duration in seconds for raw 16-bit PCM bytes."""
    bytes_per_sec = sample_rate * channels * 2
    if bytes_per_sec <= 0:
        return 0.0
    return round(len(pcm_bytes) / bytes_per_sec, 3)


def generate_silence_or_tone_pcm16(
    duration_sec: float = 0.25,
    sample_rate: int = 16000,
    freq_hz: float = 0.0,
) -> bytes:
    """Generate mono PCM16 silence (freq_hz=0) or a soft sine tone for tests/mocks."""
    total_samples = max(1, int(duration_sec * sample_rate))
    if freq_hz <= 0:
        return b"\x00\x00" * total_samples
    amplitude = 2500
    samples = [
        int(amplitude * math.sin(2.0 * math.pi * freq_hz * (i / sample_rate)))
        for i in range(total_samples)
    ]
    return struct.pack(f"<{total_samples}h", *samples)
