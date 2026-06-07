# Verbatim launcher: creates the venv + installs deps on first run,
# resolves ffmpeg (prewarm), then starts the dev server.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "[verbatim] Creating virtual environment..."
    py -m venv .venv
    & $python -m pip install --upgrade pip
    & $python -m pip install -r requirements.txt
}

# Resolve ffmpeg/ffprobe once (instant no-op when already resolved;
# static-ffmpeg downloads ~100 MB of binaries on the very first run).
& $python -c "from app.media import prewarm; prewarm(verbose=True)"

& $python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
