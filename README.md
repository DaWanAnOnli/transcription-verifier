# Verbatim — SRT transcription verification

A local web app to verify SRT transcriptions against their source audio/video,
chunk by chunk: play each chunk's audio next to its subtitle text, correct the
text, mark chunks finished, and export a final corrected SRT once every chunk
is verified. Every save, finish-toggle, and export is recorded with a
timestamp; progress survives restarts; multiple jobs can run side by side.
**The original SRT file is never modified.**

> Status: under construction. Built in reviewed milestones —
> M1 scaffold + core logic ✓ · M2 job pipeline · M3 editing APIs ·
> M4 dashboard UI · M5 editor UI · M6 hardening + docs.

## Quick start

```powershell
.\run.ps1     # creates .venv + installs deps on first run, resolves ffmpeg, starts the server
```

Then open http://127.0.0.1:8000.

Manual setup:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pytest          # fast test suite (no ffmpeg needed)
python -m uvicorn app.main:app --port 8000
```

## ffmpeg

No system ffmpeg install is required. Binaries are resolved in this order:

1. `VERBATIM_FFMPEG` / `VERBATIM_FFPROBE` environment variables (paths to binaries)
2. `ffmpeg` / `ffprobe` on the system `PATH`
3. The pip-installed `static-ffmpeg` package — **downloads ~100 MB of binaries
   on first use** (one-time; needs network)

`run.ps1` performs this resolution at every launch (instant once resolved).

## Data layout

All app state lives in `data/` (gitignored): the SQLite database plus one
directory per job (`original.srt` kept byte-identical, the uploaded media,
the extracted audio track, and `exports/`). Back up `data/` to back up
everything; delete it to reset the app.

*(Full documentation lands in milestone M6.)*
