#!/usr/bin/env bash
# Start the FactorForge backend with the LLM key read from macOS Keychain.
# The key never touches .env, shell history or Dropbox.
# One-time setup: security add-generic-password -a "$USER" -s drai-gateway -w
set -euo pipefail
cd "$(dirname "$0")"

# Refuse to start a second copy; say which process holds the port.
if pid=$(lsof -tiTCP:8000 -sTCP:LISTEN 2>/dev/null) && [ -n "$pid" ]; then
  echo "Port 8000 is already in use by PID $pid: $(ps -o command= -p "$pid" | cut -c1-80)" >&2
  echo "A backend may already be running; open http://localhost:3000 and use it." >&2
  echo "To restart instead (this also kills any running mining job): kill $pid && ./run-backend.sh" >&2
  exit 1
fi

OPENAI_API_KEY="$(security find-generic-password -a "$USER" -s drai-gateway -w)" || {
  echo "No Keychain entry 'drai-gateway'. Add it with:" >&2
  echo "  security add-generic-password -a \"\$USER\" -s drai-gateway -w" >&2
  exit 1
}
export OPENAI_API_KEY
# The embedding client reads its own key variable; reuse the same gateway key.
EMBEDDING_API_KEY="$OPENAI_API_KEY"
export EMBEDDING_API_KEY
export BACKEND_HOST=127.0.0.1   # localhost only, not reachable from the network

source .venv/bin/activate
cd frontend-v2
exec python backend/app.py
