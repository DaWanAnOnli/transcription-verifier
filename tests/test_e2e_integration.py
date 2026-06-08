"""End-to-end workflow against REAL ffmpeg, driven through the HTTP API.

This is the milestone-6 acceptance test: it proves the whole product loop
(upload -> real probe/extract -> chunked edit -> save -> finish -> export ->
resume) works with genuine media processing, and re-verifies the binding
invariants on a real run. Marked ``integration`` (opt-in: ``pytest -m
integration``); skips with a clear reason when no ffmpeg can be resolved.
"""
import hashlib

import pytest

from app import media
from tests.fixtures.gen_fixtures import make_srt_bytes, make_wav_bytes

pytestmark = pytest.mark.integration


@pytest.fixture()
def real_client(monkeypatch):
    # Flip OFF the fake backend the autouse fixture set; keep its temp data dir
    # and synchronous processing.
    monkeypatch.setenv("VERBATIM_FAKE_MEDIA", "0")
    try:
        media.resolve_binaries(refresh=True)
    except media.MediaError as exc:
        pytest.skip(f"ffmpeg unavailable — run prewarm or set VERBATIM_FFMPEG ({exc})")

    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app()) as client:
        yield client


def _multipart(srt_bytes, wav_bytes, name, window_seconds):
    import io

    return {
        "data": {"name": name, "window_seconds": str(window_seconds)},
        "files": {
            "srt": ("real.srt", io.BytesIO(srt_bytes), "application/x-subrip"),
            "media": ("real.wav", io.BytesIO(wav_bytes), "audio/wav"),
        },
    }


def test_full_workflow_with_real_ffmpeg(real_client):
    client = real_client
    # A real ~12 s tone + subtitles spread so a 5 s window yields several chunks.
    wav = make_wav_bytes(duration_s=12.0)
    cues = [
        (500, 2_000, "First line."),
        (3_000, 4_500, "Second line with a typo: teh cat."),
        (6_000, 8_000, "Third line."),
        (9_500, 11_500, "Fourth and final line."),
    ]
    srt_bytes = make_srt_bytes(cues)
    original_hash = hashlib.sha256(srt_bytes).hexdigest()

    # ---- create + real processing ----
    res = client.post("/api/jobs", **_multipart(srt_bytes, wav, "Real E2E", 5))
    assert res.status_code == 202
    job_id = res.json()["id"]

    detail = client.get(f"/api/jobs/{job_id}").json()
    assert detail["status"] == "ready", detail
    assert 11_500 <= detail["duration_ms"] <= 12_500  # real ffprobe duration
    assert detail["chunk_count"] >= 2
    assert detail["audio_mime"] in ("audio/mp4", "audio/mpeg")
    # chunks tile the whole timeline, no cue split
    assert detail["chunks"][0]["start_ms"] == 0
    assert detail["chunks"][-1]["end_ms"] == detail["timeline_ms"]
    assert sum(c["cue_count"] for c in detail["chunks"]) == 4

    # ---- real audio playback (HTTP Range) ----
    full = client.get(f"/api/jobs/{job_id}/audio")
    assert full.status_code == 200 and len(full.content) > 2_000
    part = client.get(f"/api/jobs/{job_id}/audio", headers={"Range": "bytes=0-499"})
    assert part.status_code == 206
    assert len(part.content) == 500
    assert part.content == full.content[:500]

    # ---- find the chunk holding cue #1 (the typo) and fix it ----
    def chunk_of(cue_index):
        for chunk in detail["chunks"]:
            cd = client.get(f"/api/jobs/{job_id}/chunks/{chunk['idx']}").json()
            if any(c["cue_index"] == cue_index for c in cd["cues"]):
                return chunk["idx"]
        raise AssertionError("cue not found in any chunk")

    typo_idx = chunk_of(1)
    fixed = client.put(
        f"/api/jobs/{job_id}/chunks/{typo_idx}",
        json={"cues": [{"cue_index": 1, "text": "Second line with a typo: the cat."}]},
    ).json()
    assert fixed["changed"] is True
    assert client.get(f"/api/jobs/{job_id}").json()["changed_count"] == 1

    # ---- changed-vs-ORIGINAL: revert and save -> not changed ----
    reverted = client.put(
        f"/api/jobs/{job_id}/chunks/{typo_idx}",
        json={"cues": [{"cue_index": 1, "text": "Second line with a typo: teh cat."}]},
    ).json()
    assert reverted["changed"] is False
    assert client.get(f"/api/jobs/{job_id}").json()["changed_count"] == 0
    # re-apply the real fix for the export check
    client.put(
        f"/api/jobs/{job_id}/chunks/{typo_idx}",
        json={"cues": [{"cue_index": 1, "text": "Second line with a typo: the cat."}]},
    )

    # ---- finish gating: export blocked until all finished ----
    assert client.post(f"/api/jobs/{job_id}/export").status_code == 409
    for chunk in detail["chunks"]:
        out = client.put(
            f"/api/jobs/{job_id}/chunks/{chunk['idx']}/finished", json={"finished": True}
        ).json()
    assert out["all_finished"] is True

    # ---- export + content correctness ----
    created = client.post(f"/api/jobs/{job_id}/export")
    assert created.status_code == 201
    filename = created.json()["filename"]
    exported = client.get(f"/api/jobs/{job_id}/exports/{filename}").content.decode("utf-8")

    from app import srt_utils

    out_cues = srt_utils.parse_srt_bytes(exported.encode("utf-8")).cues
    orig_cues = srt_utils.parse_srt_bytes(srt_bytes).cues
    # timings + numbering identical to the original; only the typo text changed
    assert [(c.srt_number, c.start_ms, c.end_ms) for c in out_cues] == [
        (c.srt_number, c.start_ms, c.end_ms) for c in orig_cues
    ]
    assert out_cues[1].text == "Second line with a typo: the cat."
    assert out_cues[0].text == "First line."

    # ---- original SRT is byte-identical after the whole workflow ----
    from app import config

    stored = (config.job_dir(job_id) / "original.srt").read_bytes()
    assert hashlib.sha256(stored).hexdigest() == original_hash

    # ---- resume: position persists ----
    client.put(f"/api/jobs/{job_id}/position", json={"chunk_index": detail["chunk_count"] - 1})
    assert client.get(f"/api/jobs/{job_id}").json()["last_chunk_index"] == detail["chunk_count"] - 1

    # ---- full audit trail recorded with timestamps ----
    events = client.get(f"/api/jobs/{job_id}/events").json()
    types = [e["type"] for e in events]
    assert "job_created" in types and "job_ready" in types
    assert types.count("chunk_saved") == 3  # fix, revert, re-fix
    assert types.count("finish_set") == detail["chunk_count"]
    assert types.count("export") == 1
    assert all(e["ts"].endswith("Z") for e in events)


def test_mkv_container_is_format_independent(real_client, tmp_path):
    """Prove format independence: wrap audio in an MKV and process it."""
    client = real_client
    binaries = media.resolve_binaries()

    import subprocess

    wav = tmp_path / "tone.wav"
    wav.write_bytes(make_wav_bytes(duration_s=4.0))
    mkv = tmp_path / "clip.mkv"
    result = subprocess.run(
        [binaries.ffmpeg, "-y", "-i", str(wav), "-c:a", "libvorbis", str(mkv)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0 or not mkv.exists():
        pytest.skip("this ffmpeg build cannot produce an MKV/vorbis fixture")

    import io

    res = client.post(
        "/api/jobs",
        data={"name": "MKV test", "window_seconds": "5"},
        files={
            "srt": ("c.srt", io.BytesIO(make_srt_bytes([(0, 2_000, "mkv cue")])), "application/x-subrip"),
            "media": ("clip.mkv", io.BytesIO(mkv.read_bytes()), "video/x-matroska"),
        },
    )
    assert res.status_code == 202
    detail = client.get(f"/api/jobs/{res.json()['id']}").json()
    assert detail["status"] == "ready", detail.get("error")
    assert detail["audio_mime"] in ("audio/mp4", "audio/mpeg")
