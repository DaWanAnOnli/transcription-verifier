import pytest


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path, monkeypatch):
    """Point the app at a per-test data dir and deterministic backends."""
    monkeypatch.setenv("VERBATIM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VERBATIM_FAKE_MEDIA", "1")
    monkeypatch.setenv("VERBATIM_SYNC_PROCESSING", "1")
    monkeypatch.delenv("VERBATIM_FFMPEG", raising=False)
    monkeypatch.delenv("VERBATIM_FFPROBE", raising=False)


@pytest.fixture()
def client():
    """TestClient against a freshly-built app (after env isolation)."""
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app()) as test_client:
        yield test_client
