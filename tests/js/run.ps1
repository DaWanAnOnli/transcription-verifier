# Runs the headless frontend logic/render tests against a throwaway server.
# These exercise the REAL app/static/js modules (store, player, editor) with a
# DOM-free + minimal-shim harness — there is no browser/build step by design.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location $root

$python = Join-Path $root ".venv\Scripts\python.exe"
$port = 8150
$dataDir = Join-Path $env:TEMP ("verbatim-jstest-" + [guid]::NewGuid().ToString("N").Substring(0, 8))

$env:VERBATIM_DATA_DIR = $dataDir
$env:VERBATIM_FAKE_MEDIA = "1"
$env:VERBATIM_SYNC_PROCESSING = "1"

$proc = Start-Process -FilePath $python `
  -ArgumentList "-m", "uvicorn", "app.main:app", "--port", "$port" `
  -PassThru -WindowStyle Hidden
try {
  Start-Sleep -Seconds 4
  $env:BASE_URL = "http://127.0.0.1:$port"
  $failed = 0
  node tests\js\editor_logic.test.mjs;  if ($LASTEXITCODE -ne 0) { $failed = 1 }
  node tests\js\editor_render.test.mjs; if ($LASTEXITCODE -ne 0) { $failed = 1 }
  exit $failed
} finally {
  Stop-Process -Id $proc.Id -Force
  Remove-Item -Recurse -Force $dataDir -ErrorAction SilentlyContinue
  Remove-Item Env:\VERBATIM_DATA_DIR, Env:\VERBATIM_FAKE_MEDIA, Env:\VERBATIM_SYNC_PROCESSING, Env:\BASE_URL -ErrorAction SilentlyContinue
}
