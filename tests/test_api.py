"""HTTP API tests (TestClient, FakeBackend, synchronous processing)."""
import io

from app import config, db
from tests.fixtures.gen_fixtures import SAMPLE_SRT, make_wav_bytes


def post_job(client, *, name="API job", window_seconds=30, srt_data=SAMPLE_SRT, media_name="tone.wav"):
    return client.post(
        "/api/jobs",
        data={"name": name, "window_seconds": str(window_seconds)},
        files={
            "srt": ("sample.srt", io.BytesIO(srt_data), "application/x-subrip"),
            "media": (media_name, io.BytesIO(make_wav_bytes(3.0)), "audio/wav"),
        },
    )


# ---------------------------------------------------------------- create

def test_create_job_202_then_ready(client):
    response = post_job(client)
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "processing"

    detail = client.get(f"/api/jobs/{body['id']}").json()
    assert detail["status"] == "ready"  # sync processing in tests
    assert detail["cue_count"] == 3
    assert detail["chunk_count"] == len(detail["chunks"])
    assert detail["last_chunk_index"] == 0
    assert detail["exports"] == []


def test_create_job_bad_srt_400(client):
    response = client.post(
        "/api/jobs",
        files={
            "srt": ("bad.srt", io.BytesIO(b"garbage"), "text/plain"),
            "media": ("tone.wav", io.BytesIO(make_wav_bytes(1.0)), "audio/wav"),
        },
    )
    assert response.status_code == 400
    assert "parse" in response.json()["detail"].lower() or "srt" in response.json()["detail"].lower()


def test_create_job_window_out_of_range_422(client):
    assert post_job(client, window_seconds=4).status_code == 422
    assert post_job(client, window_seconds=601).status_code == 422


def test_create_job_missing_files_422(client):
    assert client.post("/api/jobs", data={"name": "x"}).status_code == 422


def test_create_job_defaults_window_and_name(client):
    response = client.post(
        "/api/jobs",
        files={
            "srt": ("sample.srt", io.BytesIO(SAMPLE_SRT), "application/x-subrip"),
            "media": ("My Clip.wav", io.BytesIO(make_wav_bytes(1.0)), "audio/wav"),
        },
    )
    assert response.status_code == 202
    detail = client.get(f"/api/jobs/{response.json()['id']}").json()
    assert detail["window_ms"] == config.DEFAULT_WINDOW_SECONDS * 1000
    assert detail["name"] == "My Clip"


# ---------------------------------------------------------------- list/get

def test_list_jobs(client):
    first = post_job(client, name="one").json()["id"]
    second = post_job(client, name="two").json()["id"]
    listed = client.get("/api/jobs").json()
    assert {first, second} <= {j["id"] for j in listed}
    for job in listed:
        assert {"id", "name", "status", "finished_count", "changed_count", "exported"} <= set(job)


def test_get_unknown_job_404(client):
    assert client.get("/api/jobs/nope").status_code == 404


# ---------------------------------------------------------------- delete

def test_delete_job_204_and_files_gone(client):
    job_id = post_job(client).json()["id"]
    job_path = config.job_dir(job_id)
    assert job_path.exists()
    assert client.delete(f"/api/jobs/{job_id}").status_code == 204
    assert not job_path.exists()
    assert client.delete(f"/api/jobs/{job_id}").status_code == 404
    assert client.get(f"/api/jobs/{job_id}").status_code == 404


def test_delete_processing_job_409(client):
    job_id = post_job(client).json()["id"]
    conn = db.get_conn()
    with conn:
        conn.execute("UPDATE jobs SET status = 'processing' WHERE id = ?", (job_id,))
    response = client.delete(f"/api/jobs/{job_id}")
    assert response.status_code == 409
    assert "processing" in response.json()["detail"]


# ---------------------------------------------------------------- reprocess

def test_reprocess_error_job_202(client):
    job_id = post_job(client).json()["id"]
    conn = db.get_conn()
    with conn:
        conn.execute("UPDATE jobs SET status = 'error', error = 'x' WHERE id = ?", (job_id,))
    response = client.post(f"/api/jobs/{job_id}/reprocess")
    assert response.status_code == 202
    assert client.get(f"/api/jobs/{job_id}").json()["status"] == "ready"


def test_reprocess_ready_job_409(client):
    job_id = post_job(client).json()["id"]
    assert client.post(f"/api/jobs/{job_id}/reprocess").status_code == 409
    assert client.post("/api/jobs/missing/reprocess").status_code == 404


# ---------------------------------------------------------------- static/SPA

def test_index_served(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]


def test_spa_fallback_serves_index(client):
    response = client.get("/jobs/some-id/chunks/3")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]


def test_unknown_api_route_is_json_404(client):
    response = client.get("/api/definitely-not-a-route")
    assert response.status_code == 404
    assert "application/json" in response.headers["content-type"]


# ================================================================ M3: editing

def ready_job(client, **kwargs):
    job_id = post_job(client, **kwargs).json()["id"]
    detail = client.get(f"/api/jobs/{job_id}").json()
    assert detail["status"] == "ready"
    return job_id, detail


def finish_all(client, job_id):
    detail = client.get(f"/api/jobs/{job_id}").json()
    last = None
    for chunk in detail["chunks"]:
        last = client.put(
            f"/api/jobs/{job_id}/chunks/{chunk['idx']}/finished", json={"finished": True}
        )
        assert last.status_code == 200
    return last.json()


def test_chunk_get_put_roundtrip(client):
    job_id, detail = ready_job(client)
    chunk = client.get(f"/api/jobs/{job_id}/chunks/0")
    assert chunk.status_code == 200
    body = chunk.json()
    assert {"idx", "start_ms", "end_ms", "finished", "changed", "has_prev", "has_next", "cues", "history"} <= set(body)

    target = next(c for c in body["cues"])
    saved = client.put(
        f"/api/jobs/{job_id}/chunks/0",
        json={"cues": [{"cue_index": target["cue_index"], "text": "edited via api"}]},
    )
    assert saved.status_code == 200
    assert saved.json()["changed"] is True
    assert any(c["current_text"] == "edited via api" for c in saved.json()["cues"])
    assert any(e["type"] == "chunk_saved" for e in saved.json()["history"])

    # job summary reflects the changed chunk count
    summary = client.get(f"/api/jobs/{job_id}").json()
    assert summary["changed_count"] == 1


def test_chunk_404s(client):
    job_id, _ = ready_job(client)
    assert client.get(f"/api/jobs/{job_id}/chunks/999").status_code == 404
    assert client.get("/api/jobs/missing/chunks/0").status_code == 404
    assert client.put(
        f"/api/jobs/{job_id}/chunks/999", json={"cues": []}
    ).status_code == 404


def test_save_cue_not_in_chunk_422(client):
    job_id, _ = ready_job(client)
    response = client.put(
        f"/api/jobs/{job_id}/chunks/0",
        json={"cues": [{"cue_index": 12345, "text": "x"}]},
    )
    assert response.status_code == 422
    assert "12345" in response.json()["detail"]


def test_save_while_processing_409(client):
    job_id, _ = ready_job(client)
    from app import db
    conn = db.get_conn()
    with conn:
        conn.execute("UPDATE jobs SET status = 'processing' WHERE id = ?", (job_id,))
    response = client.put(
        f"/api/jobs/{job_id}/chunks/0",
        json={"cues": [{"cue_index": 0, "text": "x"}]},
    )
    assert response.status_code == 409


def test_finished_toggle_and_export_flow(client):
    job_id, detail = ready_job(client)
    # export blocked while unfinished
    blocked = client.post(f"/api/jobs/{job_id}/export")
    assert blocked.status_code == 409

    final = finish_all(client, job_id)
    assert final["all_finished"] is True

    exported = client.post(f"/api/jobs/{job_id}/export")
    assert exported.status_code == 201
    filename = exported.json()["filename"]
    assert exported.json()["exported_at"].endswith("Z")

    listed = client.get(f"/api/jobs/{job_id}/exports")
    assert listed.status_code == 200
    assert [e["filename"] for e in listed.json()] == [filename]

    download = client.get(f"/api/jobs/{job_id}/exports/{filename}")
    assert download.status_code == 200
    assert b"Hello there." in download.content

    # un-finish -> export blocked again, existing export retained
    client.put(f"/api/jobs/{job_id}/chunks/0/finished", json={"finished": False})
    assert client.post(f"/api/jobs/{job_id}/export").status_code == 409
    assert client.get(f"/api/jobs/{job_id}/exports").json()


def test_export_download_traversal_blocked(client):
    job_id, _ = ready_job(client)
    # backslash traversal stays in one path segment -> reaches the handler -> 400 guard
    backslash = client.get(f"/api/jobs/{job_id}/exports/..%5Coriginal.srt")
    assert backslash.status_code == 400
    # encoded slash is decoded by the router before matching, so the path no longer
    # fits the single-segment {filename} route -> 404, never reaches the filesystem
    encoded_slash = client.get(f"/api/jobs/{job_id}/exports/..%2F..%2Fverbatim.db")
    assert encoded_slash.status_code == 404
    assert client.get(f"/api/jobs/{job_id}/exports/missing.srt").status_code == 404
    # nothing above may ever leak file bytes
    for response in (backslash, encoded_slash):
        assert b"-->" not in response.content and b"SQLite" not in response.content


def test_position_endpoint(client):
    job_id, detail = ready_job(client, window_seconds=5)
    count = detail["chunk_count"]
    assert count > 1
    assert client.put(f"/api/jobs/{job_id}/position", json={"chunk_index": count - 1}).status_code == 204
    assert client.get(f"/api/jobs/{job_id}").json()["last_chunk_index"] == count - 1
    assert client.put(f"/api/jobs/{job_id}/position", json={"chunk_index": count}).status_code == 422
    assert client.put("/api/jobs/missing/position", json={"chunk_index": 0}).status_code == 404


def test_working_srt_download(client):
    job_id, _ = ready_job(client)
    client.put(
        f"/api/jobs/{job_id}/chunks/0",
        json={"cues": [{"cue_index": 0, "text": "working copy text"}]},
    )
    response = client.get(f"/api/jobs/{job_id}/working.srt")
    assert response.status_code == 200
    assert "working copy text" in response.text
    assert "attachment" in response.headers["content-disposition"]

    from app import db
    conn = db.get_conn()
    with conn:
        conn.execute("UPDATE jobs SET status = 'error' WHERE id = ?", (job_id,))
    assert client.get(f"/api/jobs/{job_id}/working.srt").status_code == 409


def test_audio_range_requests(client):
    job_id, _ = ready_job(client)

    full = client.get(f"/api/jobs/{job_id}/audio")
    assert full.status_code == 200
    assert full.headers["content-type"] == "audio/mp4"
    assert len(full.content) > 1_000

    partial = client.get(f"/api/jobs/{job_id}/audio", headers={"Range": "bytes=0-99"})
    assert partial.status_code == 206
    assert len(partial.content) == 100
    assert partial.headers["content-range"].startswith("bytes 0-99/")
    assert partial.content == full.content[:100]

    tail = client.get(f"/api/jobs/{job_id}/audio", headers={"Range": "bytes=100-199"})
    assert tail.status_code == 206
    assert tail.content == full.content[100:200]


def test_audio_404_for_unprocessed_job(client):
    import io as _io
    response = client.post(
        "/api/jobs",
        files={
            "srt": ("sample.srt", _io.BytesIO(SAMPLE_SRT), "application/x-subrip"),
            "media": ("clip.mp4", _io.BytesIO(b"FAKE:NOAUDIO"), "video/mp4"),
        },
    )
    job_id = response.json()["id"]
    assert client.get(f"/api/jobs/{job_id}").json()["status"] == "error"
    assert client.get(f"/api/jobs/{job_id}/audio").status_code == 404


def test_events_endpoint(client):
    job_id, _ = ready_job(client)
    client.put(
        f"/api/jobs/{job_id}/chunks/0",
        json={"cues": [{"cue_index": 0, "text": "evented"}]},
    )
    client.put(f"/api/jobs/{job_id}/chunks/0/finished", json={"finished": True})

    events = client.get(f"/api/jobs/{job_id}/events").json()
    types = [e["type"] for e in events]
    assert types[0] == "finish_set" and "chunk_saved" in types and types[-1] == "job_created"

    filtered = client.get(f"/api/jobs/{job_id}/events", params={"chunk_idx": 0}).json()
    assert {e["type"] for e in filtered} == {"chunk_saved", "finish_set"}

    limited = client.get(f"/api/jobs/{job_id}/events", params={"limit": 1}).json()
    assert len(limited) == 1
    assert client.get("/api/jobs/missing/events").status_code == 404
