@echo off
cd /d "%~dp0"
echo === ClipForge Setup ^& Launch ===
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo [WARN] FFmpeg not found on PATH. Install it with: winget install Gyan.FFmpeg
  echo        Then restart this window.
  pause
  exit /b 1
)
if not exist ".venv" (
  echo Creating Python virtual environment...
  python -m venv .venv
)
call .venv\Scripts\activate.bat
echo Installing dependencies...
pip install -q -r requirements.txt
echo Starting ClipForge at http://127.0.0.1:8080 ...
start "" "http://127.0.0.1:8080"
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8080
