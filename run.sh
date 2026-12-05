#!/bin/bash
# 1on1 코칭 시뮬레이터 실행: ./run.sh
cd "$(dirname "$0")" || exit 1
URL="http://127.0.0.1:8780"
if lsof -ti tcp:8780 -sTCP:LISTEN >/dev/null 2>&1; then  # 이미 켜져 있으면 페이지만 연다.
  open "$URL"
  exit 0
fi
(sleep 1 && open "$URL") &
exec /usr/bin/python3 app.py
