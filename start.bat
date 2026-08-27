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
start "" http://localhost:8080/
python server.py --port 8080
pause
