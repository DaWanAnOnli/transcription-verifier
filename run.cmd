@echo off
REM Verbatim launcher for Windows. Being a batch file, this is NOT subject to
REM PowerShell's script-execution policy, so it runs on a fresh machine with no
REM extra steps. It creates the venv + installs deps on first run, resolves
REM ffmpeg, then starts the dev server. (run.ps1 does the same for PowerShell.)
setlocal
cd /d "%~dp0"

set "PYTHON=.venv\Scripts\python.exe"

if exist "%PYTHON%" goto run

echo [verbatim] Creating virtual environment...
where py >nul 2>nul && ( py -m venv .venv ) || ( python -m venv .venv )
if not exist "%PYTHON%" goto nopython

echo [verbatim] Installing dependencies...
"%PYTHON%" -m pip install --upgrade pip
"%PYTHON%" -m pip install -r requirements.txt
if errorlevel 1 goto pipfail

:run
echo [verbatim] Resolving ffmpeg (the very first run downloads ~100 MB)...
"%PYTHON%" -c "from app.media import prewarm; prewarm(verbose=True)"

echo [verbatim] Starting server at http://127.0.0.1:8000  (press Ctrl+C to stop)
"%PYTHON%" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
goto end

:nopython
echo.
echo [verbatim] ERROR: could not create the virtual environment.
echo            Install Python 3.14 from https://www.python.org/downloads/ and try again.
echo            (The python.org installer includes the "py" launcher used here.)
echo.
pause
exit /b 1

:pipfail
echo.
echo [verbatim] ERROR: failed to install dependencies (see the messages above).
echo.
pause
exit /b 1

:end
