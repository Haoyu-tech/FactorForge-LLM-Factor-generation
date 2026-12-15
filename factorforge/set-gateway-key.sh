#!/usr/bin/env bash
# Store a new DRAI gateway API key in macOS Keychain, but only after the
# gateway has accepted it. Then restart the FactorForge backend.
# Run this in Terminal.app (needs an interactive prompt). The key is never
# echoed, never written to .env, and never lands in shell history.
set -euo pipefail
cd "$(dirname "$0")"

GATEWAY="https://agentgateway.dev.drai.auckland.ac.nz/v1"

printf 'Paste the DRAI gateway API key (input hidden): '
IFS= read -rs KEY; echo
KEY="$(printf '%s' "$KEY" | tr -d '[:space:]')"
if [ -z "$KEY" ]; then echo "Nothing entered. Aborting." >&2; exit 1; fi
echo "Key length: ${#KEY} characters"

printf 'Testing against %s ... ' "$GATEWAY"
CODE="$(curl -s -m 20 -o /tmp/drai-models.json -w '%{http_code}' -H "Authorization: Bearer $KEY" "$GATEWAY/models" || true)"
if [ "$CODE" != "200" ]; then
  echo "REJECTED (HTTP $CODE). Keychain left unchanged."
  head -c 200 /tmp/drai-models.json; echo
  exit 1
fi
echo "accepted."
python3 -c 'import json; print("Models:", ", ".join(m["id"] for m in json.load(open("/tmp/drai-models.json"))["data"]))' || true
rm -f /tmp/drai-models.json

security delete-generic-password -a "$USER" -s drai-gateway >/dev/null 2>&1 || true
security add-generic-password -a "$USER" -s drai-gateway -w "$KEY"
echo "Stored in Keychain (service: drai-gateway)."

echo "Restarting backend ..."
lsof -ti :8000 | xargs kill 2>/dev/null || true
sleep 2
nohup ./run-backend.sh > /tmp/factorforge-backend.log 2>&1 &
sleep 6
if curl -s -m 5 http://localhost:8000/api/health | grep -q healthy; then
  echo "Backend is up on http://localhost:8000 with the new key."
else
  echo "Backend did not report healthy; see /tmp/factorforge-backend.log" >&2
  exit 1
fi
