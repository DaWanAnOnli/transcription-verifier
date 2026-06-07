from datetime import timedelta

import pytest

from app.errors import BadSrt
from app.srt_utils import (
    compose_cues,
    decode_srt_bytes,
    ms_to_td,
    parse_srt_bytes,
    td_to_ms,
)
from tests.fixtures.gen_fixtures import SAMPLE_CUES, SAMPLE_SRT, make_srt_bytes


# ---------- time conversions ----------

@pytest.mark.parametrize("ms", [0, 1, 999, 1_000, 61_001, 3_599_999, 86_400_000, 359_999_999])
def test_ms_roundtrip_exact(ms):
    assert td_to_ms(ms_to_td(ms)) == ms


def test_td_to_ms_floors_sub_millisecond():
    assert td_to_ms(timedelta(microseconds=1_999)) == 1
    assert td_to_ms(timedelta(hours=1, milliseconds=1)) == 3_600_001


# ---------- parsing ----------

def test_parse_sample():
    parsed = parse_srt_bytes(SAMPLE_SRT)
    assert parsed.encoding == "utf-8"
    assert parsed.warnings == ()
    assert [c.cue_index for c in parsed.cues] == [0, 1, 2]
    assert [c.srt_number for c in parsed.cues] == [1, 2, 3]
    assert [(c.start_ms, c.end_ms) for c in parsed.cues] == [
        (500, 2_000),
        (2_500, 4_000),
        (5_000, 8_250),
    ]
    assert [c.text for c in parsed.cues] == [text for _, _, text in SAMPLE_CUES]


def test_parse_preserves_tags_and_multiline():
    parsed = parse_srt_bytes(SAMPLE_SRT)
    assert parsed.cues[1].text == "General <i>Kenobi</i>!"
    assert parsed.cues[2].text == "Multi-line cue:\nsecond line here."


def test_parse_crlf_input_normalises_text():
    data = make_srt_bytes(SAMPLE_CUES, eol="\r\n")
    parsed = parse_srt_bytes(data)
    for cue in parsed.cues:
        assert "\r" not in cue.text
    assert parsed.cues[2].text == "Multi-line cue:\nsecond line here."


def test_parse_preserves_nonsequential_numbering():
    data = make_srt_bytes(SAMPLE_CUES, numbers=[10, 20, 30])
    parsed = parse_srt_bytes(data)
    assert [c.srt_number for c in parsed.cues] == [10, 20, 30]


def test_parse_ass_style_braces_preserved():
    data = make_srt_bytes([(0, 1_000, "{\\an8}Top of screen")])
    parsed = parse_srt_bytes(data)
    assert parsed.cues[0].text == "{\\an8}Top of screen"


def test_parse_empty_raises():
    with pytest.raises(BadSrt):
        parse_srt_bytes(b"")
    with pytest.raises(BadSrt):
        parse_srt_bytes(b"   \n\n  ")


def test_parse_garbage_raises():
    with pytest.raises(BadSrt):
        parse_srt_bytes(b"this is not\nan srt file at all")


def test_parse_inverted_timing_clamped_with_warning():
    # end before start
    data = make_srt_bytes([(5_000, 4_000, "backwards")])
    parsed = parse_srt_bytes(data)
    cue = parsed.cues[0]
    assert (cue.start_ms, cue.end_ms) == (5_000, 5_000)
    assert any("zero-duration" in w for w in parsed.warnings)


# ---------- encoding ladder ----------

def test_decode_utf8_bom():
    data = b"\xef\xbb\xbf" + SAMPLE_SRT
    text, encoding = decode_srt_bytes(data)
    assert encoding == "utf-8-sig"
    assert not text.startswith("﻿")
    parsed = parse_srt_bytes(data)
    assert parsed.encoding == "utf-8-sig"
    assert parsed.warnings == ()  # BOM'd UTF-8 is still UTF-8: no warning


def test_decode_cp1252_with_warning():
    data = make_srt_bytes([(0, 1_000, "café au lait")], encoding="cp1252")
    # 0xE9 alone is invalid UTF-8, so the ladder falls through to cp1252.
    parsed = parse_srt_bytes(data)
    assert parsed.encoding == "cp1252"
    assert parsed.cues[0].text == "café au lait"
    assert any("cp1252" in w for w in parsed.warnings)


def test_decode_falls_back_to_latin1():
    # 0x81 is undefined in cp1252 -> latin-1 catches it.
    base = make_srt_bytes([(0, 1_000, "odd byte: X")])
    data = base.replace(b"X", b"\x81")
    parsed = parse_srt_bytes(data)
    assert parsed.encoding == "latin-1"
    assert any("latin-1" in w for w in parsed.warnings)


def test_decode_utf8_multibyte_no_warning():
    data = make_srt_bytes([(0, 1_000, "naïve — déjà vu ☂")], encoding="utf-8")
    parsed = parse_srt_bytes(data)
    assert parsed.encoding == "utf-8"
    assert parsed.cues[0].text == "naïve — déjà vu ☂"
    assert parsed.warnings == ()


# ---------- composition / round-trip ----------

def test_compose_roundtrip_identity():
    parsed = parse_srt_bytes(SAMPLE_SRT)
    composed = compose_cues((c.srt_number, c.start_ms, c.end_ms, c.text) for c in parsed.cues)
    reparsed = parse_srt_bytes(composed.encode("utf-8"))
    assert [(c.srt_number, c.start_ms, c.end_ms, c.text) for c in reparsed.cues] == [
        (c.srt_number, c.start_ms, c.end_ms, c.text) for c in parsed.cues
    ]


def test_compose_preserves_numbering_and_uses_lf():
    composed = compose_cues([(10, 0, 1_500, "first"), (20, 2_000, 3_000, "second")])
    assert composed.startswith("10\n00:00:00,000 --> 00:00:01,500\nfirst\n")
    assert "20\n" in composed
    assert "\r" not in composed


def test_compose_timing_format_milliseconds():
    composed = compose_cues([(1, 3_661_007, 3_662_999, "tick")])
    assert "01:01:01,007 --> 01:01:02,999" in composed
