@echo off
setlocal
cd /d "%~dp0"
echo Installing / updating yt-dlp ...
python -m pip install -q -U -r requirements.txt
if errorlevel 1 (
  echo.
  echo Python not found. Install Python 3.9+ from https://www.python.org/downloads/
  echo Be sure to check "Add python.exe to PATH" during install.
  pause
  exit /b 1
)
echo Starting ... the browser opens when ready.
rem The app opens the browser itself after it has started, on the port it actually got
rem (8080, or the next free one if an older copy is still using 8080).
python server.py --port 8080 --open
pause
