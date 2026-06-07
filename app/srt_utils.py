"""SRT parsing/composition with encoding fallback.

The original uploaded bytes are never re-written; parsing produces the
in-memory representation stored in the database, and composition produces
fresh SRT text (UTF-8, ``\\n`` line endings) for exports and the on-demand
working-copy download.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Iterable

import srt as srt_lib

from .errors import BadSrt

# Tried in order. latin-1 maps every byte, so the ladder always terminates;
# anything past plain utf-8 is reported as a warning by parse_srt_bytes.
# (utf-8-sig is only attempted when a BOM is actually present — it would
# otherwise also match BOM-less UTF-8 and misreport the encoding.)
ENCODINGS = ("utf-8", "cp1252", "latin-1")
_UTF8_BOM = b"\xef\xbb\xbf"
_UTF8_ENCODINGS = {"utf-8-sig", "utf-8"}


@dataclass(frozen=True)
class ParsedCue:
    cue_index: int   # 0-based position in the file
    srt_number: int  # sequence number as written in the file (export preserves it)
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class ParsedSrt:
    cues: tuple[ParsedCue, ...]
    encoding: str
    warnings: tuple[str, ...]


def td_to_ms(td: timedelta) -> int:
    """Exact integer milliseconds (pure int math; floors sub-ms microseconds)."""
    return (td.days * 86_400 + td.seconds) * 1_000 + td.microseconds // 1_000


def ms_to_td(ms: int) -> timedelta:
    return timedelta(milliseconds=ms)


def decode_srt_bytes(data: bytes) -> tuple[str, str]:
    """Decode bytes using the encoding ladder; returns (text, encoding_used)."""
    if data.startswith(_UTF8_BOM):
        try:
            return data.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError:
            pass  # BOM followed by non-UTF-8 bytes: fall through to the ladder
    for encoding in ENCODINGS:
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise BadSrt("could not decode SRT file")  # unreachable: latin-1 accepts all bytes


def parse_srt_bytes(data: bytes) -> ParsedSrt:
    """Parse uploaded SRT bytes into cues; raises BadSrt on empty/invalid input."""
    if not data or not data.strip():
        raise BadSrt("SRT file is empty")
    text, encoding = decode_srt_bytes(data)
    try:
        subs = list(srt_lib.parse(text))
    except Exception as exc:
        raise BadSrt(f"could not parse SRT: {exc}") from exc
    if not subs:
        raise BadSrt("SRT file contains no subtitles")

    warnings: list[str] = []
    if encoding not in _UTF8_ENCODINGS:
        warnings.append(
            f"SRT was decoded as {encoding} (not UTF-8) — verify that special "
            "characters look correct."
        )

    cues: list[ParsedCue] = []
    inverted = 0
    for i, sub in enumerate(subs):
        start_ms = td_to_ms(sub.start)
        end_ms = td_to_ms(sub.end)
        if end_ms < start_ms:
            inverted += 1
            end_ms = start_ms
        number = sub.index if isinstance(sub.index, int) else i + 1
        cues.append(ParsedCue(i, number, start_ms, end_ms, sub.content))
    if inverted:
        warnings.append(
            f"{inverted} cue(s) had an end time before their start time and were "
            "treated as zero-duration."
        )
    return ParsedSrt(tuple(cues), encoding, tuple(warnings))


def compose_cues(cues: Iterable[tuple[int, int, int, str]]) -> str:
    """Compose SRT text from ``(srt_number, start_ms, end_ms, text)`` tuples.

    Numbering and timings are emitted exactly as given (no reindexing);
    output uses ``\\n`` line endings.
    """
    subs = [
        srt_lib.Subtitle(index=number, start=ms_to_td(start_ms), end=ms_to_td(end_ms), content=text)
        for number, start_ms, end_ms, text in cues
    ]
    return srt_lib.compose(subs, reindex=False)
