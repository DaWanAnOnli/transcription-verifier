import threading

from app import config, db


def test_migrate_creates_schema_and_is_idempotent():
    db.migrate()
    db.migrate()
    conn = db.get_conn()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"jobs", "chunks", "cues", "events"} <= tables
    (version,) = conn.execute("PRAGMA user_version").fetchone()
    assert version == 1


def test_pragmas_applied():
    db.migrate()
    conn = db.get_conn()
    (mode,) = conn.execute("PRAGMA journal_mode").fetchone()
    assert mode == "wal"
    (fk,) = conn.execute("PRAGMA foreign_keys").fetchone()
    assert fk == 1


def test_connections_are_per_thread():
    db.migrate()
    main_conn = db.get_conn()
    seen = {}

    def worker():
        seen["conn"] = db.get_conn()
        db.close_thread_conn()

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    assert seen["conn"] is not main_conn


def test_connection_switches_when_data_dir_changes(monkeypatch, tmp_path):
    first = db.get_conn()
    monkeypatch.setenv("VERBATIM_DATA_DIR", str(tmp_path / "other"))
    second = db.get_conn()
    assert first is not second
    assert config.db_path() == tmp_path / "other" / "verbatim.db"


def test_delete_job_cascades():
    db.migrate()
    conn = db.get_conn()
    with conn:
        conn.execute(
            "INSERT INTO jobs (id, name, status, srt_filename, media_filename, window_ms, created_at)"
            " VALUES ('j1', 'test', 'processing', 'a.srt', 'b.mp4', 30000, '2026-06-07T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO cues (job_id, cue_index, chunk_idx, start_ms, end_ms, srt_number,"
            " original_text, current_text) VALUES ('j1', 0, -1, 0, 1000, 1, 'hi', 'hi')"
        )
        conn.execute(
            "INSERT INTO events (job_id, type, ts) VALUES ('j1', 'job_created', '2026-06-07T00:00:00Z')"
        )
    with conn:
        conn.execute("DELETE FROM jobs WHERE id = 'j1'")
    assert conn.execute("SELECT COUNT(*) FROM cues").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
