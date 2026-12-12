#!/bin/bash
# Restart the FactorForge backend (port 8000) and Vite frontend (port 3000).
#
# Usage:
#   ./restart.sh          # refuses if a mining job, backtest or data build is active
#   ./restart.sh --force  # restart anyway (kills any active job)
#
# Logs: log/backend.log and log/frontend.log
set -uo pipefail
cd "$(dirname "$0")"

BACKEND_PORT=8000
FRONTEND_PORT=3000
API="http://127.0.0.1:${BACKEND_PORT}/api/v1"
FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1

listener() { lsof -tiTCP:"$1" -sTCP:LISTEN 2>/dev/null | head -n 1; }

# --- 0. Mount the CRSP all-market store (a disk image on DMASTER) ----------
# The image unmounts on every reboot or DMASTER reconnect. A missing store is
# not fatal: the S&P 500 store lives on the internal disk.
QLIB_IMAGE="/Volumes/DMASTER/Data/qlib/FactorForgeQlib.sparsebundle"
QLIB_MOUNT="/Volumes/FactorForgeQlib"
if [ -d "$QLIB_MOUNT/wrds_crsp_all" ]; then
  echo "CRSP store already mounted at $QLIB_MOUNT"
elif [ -d "$QLIB_IMAGE" ]; then
  echo "Mounting $QLIB_IMAGE"
  if hdiutil attach "$QLIB_IMAGE" >/dev/null && [ -d "$QLIB_MOUNT/wrds_crsp_all" ]; then
    echo "CRSP store mounted at $QLIB_MOUNT"
  else
    echo "Warning: could not mount $QLIB_IMAGE; CRSP universes will be unavailable." >&2
  fi
else
  echo "Warning: $QLIB_IMAGE not found (is DMASTER connected?); CRSP universes will be unavailable." >&2
fi

# --- 1. Refuse to kill active work -----------------------------------------
backend_pid=$(listener "$BACKEND_PORT")
if [ -n "$backend_pid" ] && [ "$FORCE" -eq 0 ]; then
  active=$(
    {
      curl -s -m 5 "$API/mining/tasks/list" || true
      echo
      curl -s -m 5 "$API/backtest/latest" || true
    } | python3 -c '
import sys, json
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        data = json.loads(line).get("data") or {}
    except ValueError:
        continue
    items = data.get("tasks", data) if isinstance(data, dict) else data
    if isinstance(items, dict):
        items = [items.get("task", items)]
    for t in items or []:
        if isinstance(t, dict) and t.get("status") in ("pending", "running"):
            print("  %s task %s is %s" % (t.get("type", "mining"), t.get("taskId") or t.get("task_id"), t["status"]))
'
  )
  # Backtests and data builds run as child processes; ignore the idle
  # joblib/multiprocessing resource trackers that linger after parallel work.
  children=$(pgrep -P "$backend_pid" | while read -r c; do
    cmd=$(ps -o command= -p "$c")
    if [[ "$cmd" != *resource_tracker* ]]; then echo "  child PID $c: ${cmd:0:100}"; fi
  done)
  if [ -n "$active" ] || [ -n "$children" ]; then
    echo "Not restarting: the backend has active work that a restart would kill." >&2
    [ -n "$active" ] && echo "$active" >&2
    [ -n "$children" ] && echo "$children" >&2
    echo "Wait for it to finish, or run: ./restart.sh --force" >&2
    exit 1
  fi
fi

# --- 2. Stop the running servers -------------------------------------------
for port in "$BACKEND_PORT" "$FRONTEND_PORT"; do
  pid=$(listener "$port")
  if [ -n "$pid" ]; then
    echo "Stopping PID $pid on port $port"
    pkill -P "$pid" 2>/dev/null   # child processes, incl. resource trackers
    kill "$pid"
  fi
done
for _ in $(seq 1 15); do
  [ -z "$(listener "$BACKEND_PORT")" ] && [ -z "$(listener "$FRONTEND_PORT")" ] && break
  sleep 1
done
for port in "$BACKEND_PORT" "$FRONTEND_PORT"; do
  if [ -n "$(listener "$port")" ]; then
    echo "Port $port is still in use after 15 s; aborting." >&2
    exit 1
  fi
done

# --- 3. Start fresh servers (detached, so they outlive this shell) --------
mkdir -p log
nohup ./run-backend.sh > log/backend.log 2>&1 &
(cd frontend-v2 && nohup npm run dev > ../log/frontend.log 2>&1 &)

# --- 4. Wait until both answer ---------------------------------------------
echo -n "Waiting for servers"
for _ in $(seq 1 60); do
  b=$(curl -s -o /dev/null -w "%{http_code}" -m 2 "$API/mining/tasks/list" || true)
  f=$(curl -s -o /dev/null -w "%{http_code}" -m 2 "http://localhost:${FRONTEND_PORT}" || true)
  [ "$b" = "200" ] && [ "$f" = "200" ] && break
  echo -n "."
  sleep 1
done
echo
if [ "$b" = "200" ] && [ "$f" = "200" ]; then
  echo "FactorForge is up: http://localhost:${FRONTEND_PORT}  (backend PID $(listener "$BACKEND_PORT"))"
else
  echo "Startup did not finish within 60 s (backend HTTP $b, frontend HTTP $f)." >&2
  echo "Last backend log lines:" >&2
  tail -n 15 log/backend.log >&2
  exit 1
fi
