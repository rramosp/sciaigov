#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PORT="${PORT:-8080}"
HOST="${HOST:-127.0.0.1}"

for arg in "$@"; do
  case "$arg" in
    --mock)
      export SCIAIGOV_MOCK_MODE="true"
      export SCIAIGOV_DEV_PERSONA_SWITCHER="true"
      ;;
    --port=*)
      PORT="${arg#*=}"
      ;;
  esac
done

echo "[sciaigov] Starting local portal on http://${HOST}:${PORT} (mock_mode=${SCIAIGOV_MOCK_MODE:-false})"
exec python3 -m uvicorn sciaigov.main:app --host "$HOST" --port "$PORT" --reload
