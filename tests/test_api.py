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
