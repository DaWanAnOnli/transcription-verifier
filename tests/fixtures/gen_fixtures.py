"""Deterministic test fixtures: tiny WAV audio and SRT bytes.

Import the functions from tests, or run this file directly
(``python tests/fixtures/gen_fixtures.py``) to write sample files into
``tests/fixtures/generated/`` for manual experimentation. The SRT text is
built by hand (no dependency on the ``srt`` library) so round-trip tests
exercise the app's parser against an independent producer.
"""
from __future__ import annotations

import io
import math
import struct
import wave
from pathlib import Path
from typing import Sequence


def make_wav_bytes(duration_s: float = 3.0, freq_hz: float = 440.0, rate: int = 16_000) -> bytes:
    """Mono 16-bit PCM sine tone."""
    buf = io.BytesIO()
    n_frames = int(duration_s * rate)
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(n_frames):
            sample = int(12_000 * math.sin(2 * math.pi * freq_hz * i / rate))
            frames += struct.pack("<h", sample)
        w.writeframes(bytes(frames))
    return buf.getvalue()


def _ts(ms: int) -> str:
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, milli = divmod(rem, 1_000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{milli:03d}"


def make_srt_bytes(
    cues: Sequence[tuple[int, int, str]],
    encoding: str = "utf-8",
    numbers: Sequence[int] | None = None,
    eol: str = "\n",
) -> bytes:
    """Build SRT bytes from ``(start_ms, end_ms, text)`` triples."""
    blocks = []
    for i, (start_ms, end_ms, text) in enumerate(cues):
        number = numbers[i] if numbers is not None else i + 1
        blocks.append(f"{number}{eol}{_ts(start_ms)} --> {_ts(end_ms)}{eol}{text}{eol}")
    return eol.join(blocks).encode(encoding)


SAMPLE_CUES: list[tuple[int, int, str]] = [
    (500, 2_000, "Hello there."),
    (2_500, 4_000, "General <i>Kenobi</i>!"),
    (5_000, 8_250, "Multi-line cue:\nsecond line here."),
]

SAMPLE_SRT = make_srt_bytes(SAMPLE_CUES)


if __name__ == "__main__":
    out_dir = Path(__file__).parent / "generated"
    out_dir.mkdir(exist_ok=True)
    (out_dir / "sample.wav").write_bytes(make_wav_bytes(duration_s=10.0))
    (out_dir / "sample.srt").write_bytes(
        make_srt_bytes(
            [
                (500, 2_000, "Hello there."),
                (2_500, 4_000, "General Kenobi!"),
                (5_000, 8_000, "A third line to verify."),
            ]
        )
    )
    print(f"Wrote sample.wav and sample.srt to {out_dir}")
