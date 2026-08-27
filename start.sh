#!/usr/bin/env bash
# macOS / Linux 用
cd "$(dirname "$0")"
python3 -m pip install -q -U -r requirements.txt
( sleep 2 && (xdg-open http://localhost:8080/ 2>/dev/null || open http://localhost:8080/ 2>/dev/null) ) &
exec python3 server.py --port 8080
