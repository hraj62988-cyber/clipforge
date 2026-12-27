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
where aria2c >nul 2>nul
if errorlevel 1 (
  echo [TIP] Optional: install aria2 for 16x multi-connection download speed:
  echo       winget install aria2.aria2
)
if not exist ".venv" (
  echo Creating Python virtual environment...
  python -m venv .venv
)
call .venv\Scripts\activate.bat
echo Installing/updating dependencies...
pip install -q -r requirements.txt
pip install -q -U yt-dlp >nul 2>nul
echo Starting ClipForge at http://127.0.0.1:8080 ...
start "" "http://127.0.0.1:8080"
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8080
