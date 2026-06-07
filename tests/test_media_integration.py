"""Integration tests against real ffmpeg/ffprobe binaries.

Marked ``integration`` (excluded by default; run with ``pytest -m integration``).
The first run may download ~100 MB of static-ffmpeg binaries; if nothing can
be resolved (offline), the tests skip with a clear reason instead of failing.
"""
import subprocess

import pytest

from app import media as media_mod
from app.errors import MediaError
from tests.fixtures.gen_fixtures import make_wav_bytes

pytestmark = pytest.mark.integration


@pytest.fixture()
def real_backend(monkeypatch):
    monkeypatch.setenv("VERBATIM_FAKE_MEDIA", "0")
    try:
        media_mod.resolve_binaries(refresh=True)
    except MediaError as exc:
        pytest.skip(f"ffmpeg unavailable — run prewarm or set VERBATIM_FFMPEG ({exc})")
    return media_mod.StaticFfmpegBackend()


def test_probe_real_duration(real_backend, tmp_path):
    wav = tmp_path / "tone.wav"
    wav.write_bytes(make_wav_bytes(duration_s=3.0))
    duration_ms = real_backend.probe(wav)
    assert 2_800 <= duration_ms <= 3_200


def test_extract_audio_produces_playable_file(real_backend, tmp_path):
    wav = tmp_path / "tone.wav"
    wav.write_bytes(make_wav_bytes(duration_s=3.0))
    out_path, mime = real_backend.extract_audio(wav, tmp_path)
    assert out_path.exists()
    assert out_path.stat().st_size > 1_000
    assert mime in ("audio/mp4", "audio/mpeg")
    # the extracted file must itself be probeable (round-trip sanity)
    assert 2_500 <= real_backend.probe(out_path) <= 3_500


def test_probe_rejects_video_without_audio(real_backend, tmp_path):
    binaries = media_mod.resolve_binaries()
    video_only = tmp_path / "video_only.mp4"
    generate = subprocess.run(
        [
            binaries.ffmpeg, "-y",
            "-f", "lavfi",
            "-i", "color=c=black:s=64x64:d=1",
            str(video_only),
        ],
        capture_output=True,
        text=True,
    )
    if generate.returncode != 0 or not video_only.exists() or video_only.stat().st_size == 0:
        pytest.skip("could not generate a video-only fixture with this ffmpeg build")
    with pytest.raises(MediaError, match="no audio stream"):
        real_backend.probe(video_only)


def test_probe_rejects_garbage_file(real_backend, tmp_path):
    garbage = tmp_path / "garbage.mp4"
    garbage.write_bytes(b"this is not a media file")
    with pytest.raises(MediaError):
        real_backend.probe(garbage)
