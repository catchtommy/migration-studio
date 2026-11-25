#!/usr/bin/env bash
# Starts the backend (:8000) and the UI (:5173). Ctrl+C stops both.
# With STUDIO_RUN_MODE=db (steps that change code run on agent workers), also STUDIO_WORKERS agent workers (default 1).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
export PATH="$ROOT/.tools/node/bin:$PATH"

(cd "$ROOT/backend" && .venv/bin/uvicorn app.main:app --port 8000 --reload) &
(cd "$ROOT/frontend" && npx vite --port 5173 --strictPort) &
if [ "${STUDIO_RUN_MODE:-inprocess}" = "db" ]; then
  sleep 5  # the API upgrades the database first
  for _ in $(seq "${STUDIO_WORKERS:-1}"); do
    (cd "$ROOT/backend" && .venv/bin/python -m app.worker) &
  done
fi
trap 'kill 0' EXIT
wait
