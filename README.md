# Verbatim — SRT transcription verification

A local web app for verifying SRT subtitle transcriptions against their source
audio/video, chunk by chunk. For each chunk you play just that span of audio,
read the subtitle text beside it, correct the text, and mark the chunk
finished. Every save, finish-toggle, and export is recorded with a timestamp;
progress survives restarts; multiple jobs run side by side. **The original SRT
file is never modified** — all edits live in the app's database and are emitted
fresh on export.

## How it works

- A **job** = one SRT + one media file. The media timeline is divided into
  **chunks** of roughly a chosen length (default 30 s), with boundaries snapped
  to the gaps between subtitles so **no subtitle is ever split** across chunks.
  Chunks cover the *entire* timeline — including silence — so you can also catch
  speech that was never transcribed.
- **Save** commits a chunk's edits (like a commit). Switching chunks **without
  saving discards** the edits (after a confirm prompt). A chunk is badged
  **changed** when its saved text differs from the *original* — edit it back to
  the original and save, and the badge clears.
- **Finish** marks a chunk verified (toggleable any time). When *every* chunk is
  finished, an **Export** button produces the final SRT (original timings,
  corrected text). Every export is kept and timestamped.
- **Resume**: each job remembers your last chunk; reopen it to pick up where you
  left off.

## Requirements

- **Python 3.14** (invoked as `py` on Windows) — verified on 3.14.3.
- **Node.js** is optional, only for the headless frontend tests. The app itself
  has **no build step**.
- **ffmpeg/ffprobe** — *not* required to be installed system-wide (see below).

## Quick start (Windows 11)

**Double-click `run.cmd`** (or run `run.cmd` from a terminal in this folder).

On first run this creates `.venv`, installs dependencies, resolves ffmpeg, and
starts the server at <http://127.0.0.1:8000>. Open that URL, create a job, and
start verifying.

`run.cmd` is a plain batch file, so it works on a fresh machine with no extra
steps. Prefer PowerShell? `.\run.ps1` does the exact same thing — but if you see
*"running scripts is disabled on this system"*, either run it once as
`powershell -ExecutionPolicy Bypass -File run.ps1`, or enable local scripts for
your account permanently with
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

Manual setup:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m uvicorn app.main:app --port 8000
```

## ffmpeg resolution

No system ffmpeg install is needed. Binaries are resolved in this order (first
hit wins, cached for the server's lifetime):

1. **`VERBATIM_FFMPEG` / `VERBATIM_FFPROBE`** environment variables (absolute
   paths to the binaries) — the offline escape hatch.
2. **`ffmpeg` / `ffprobe` on your `PATH`** (if you've installed them yourself).
3. The pip-installed **`static-ffmpeg`** package, which **downloads ~100 MB of
   binaries on first use** (one-time, needs network).

`run.ps1` resolves ffmpeg at every launch (instant once resolved). The very
first job — or the first launch — may pause while the binaries download. If
resolution fails, the server still starts; jobs created without ffmpeg land in
an **error** state with a clear message and a **Retry** button (retry once
ffmpeg is available).

To use ffmpeg you installed elsewhere instead of the download:

```powershell
$env:VERBATIM_FFMPEG  = "C:\path\to\ffmpeg.exe"
$env:VERBATIM_FFPROBE = "C:\path\to\ffprobe.exe"
.\run.ps1
```

## Data, backup, and reset

All application state lives in **`data/`** (gitignored):

```
data/
  verbatim.db            SQLite database (+ -wal/-shm sidecars)
  jobs/<job-id>/
    original.srt         the exact uploaded bytes — never rewritten
    media.<ext>          the uploaded media
    audio.m4a            the extracted, browser-playable audio track
    exports/             every exported SRT, timestamped
```

- **Back up** the app by copying `data/`.
- **Reset** the app by deleting `data/` (this removes every job).
- Large uploads are streamed to disk; the OS temp dir (`%TEMP%`) needs room for
  the multipart spool while an upload is in flight.

## Configuration (environment variables)

| Variable | Purpose |
|---|---|
| `VERBATIM_DATA_DIR` | Override the `data/` location |
| `VERBATIM_FFMPEG` / `VERBATIM_FFPROBE` | Explicit binary paths (step 1 above) |
| `VERBATIM_FAKE_MEDIA=1` | Use the deterministic no-ffmpeg backend (tests only) |
| `VERBATIM_SYNC_PROCESSING=1` | Process jobs inline instead of in a background thread (tests only) |

## Testing

```powershell
# Fast suite (no ffmpeg needed) — pure logic, services, and HTTP API
pytest

# Integration suite — REAL ffmpeg (first run downloads binaries); full E2E workflow
pytest -m integration

# Headless frontend tests — exercise the real store/player/editor modules
# (DOM-free + minimal-shim harness; boots a throwaway server)
.\tests\js\run.ps1
```

The fast suite covers SRT parsing/encoding, the chunking invariants
(full-timeline tiling, no split, randomized property test), the job/edit/finish/
export services (including the changed-vs-original semantics and original-SRT
byte-identity), and every API endpoint. The integration suite probes/extracts
real media and runs the entire create → edit → finish → export → resume loop,
including an MKV to prove format independence.

## Notes & limitations

- **Chunk length is fixed per job** at creation. Re-chunking would orphan
  committed edits, so to change granularity, create a new job.
- **Single user, no auth** — intended to run locally. Two browser tabs editing
  the same chunk is last-write-wins.
- The `srt` library is unmaintained but pure-Python and guarded by round-trip
  tests; it can be vendored if ever needed.

## Project layout

```
app/
  config.py errors.py db.py        configuration, typed errors, sqlite (WAL, per-thread)
  srt_utils.py chunking.py         SRT parse/compose, window-snapping chunker (pure)
  media.py                         ffmpeg resolution ladder + probe/extract backends
  jobs.py                          service layer (lifecycle, edits, events, export)
  models.py main.py                Pydantic API models, FastAPI app + routes
  static/                          vanilla-JS SPA (no build step)
tests/                             pytest suites + headless JS tests + fixtures
```

## Troubleshooting

- **First job is slow / "ffmpeg could not be resolved"** — the static-ffmpeg
  download is running or was blocked. Wait, or set `VERBATIM_FFMPEG`/
  `VERBATIM_FFPROBE`, or install ffmpeg on `PATH`, then **Retry** the job.
- **A job shows "error"** — open the dashboard to read the message and click
  **Retry**. Common cause: a media file with no audio stream.
- **Subtitles run past the end of the media** — allowed; the editor shows a
  warning and playback stops at the audio's end.
