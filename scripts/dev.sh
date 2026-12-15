#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPATH="$ROOT_DIR/services/pdf_engine:$ROOT_DIR/services/api"

echo "Starting PDFX Core FastAPI backend on http://127.0.0.1:8000 ..."
"$ROOT_DIR/.venv/bin/uvicorn" app.main:app \
  --app-dir "$ROOT_DIR/services/api" \
  --host 127.0.0.1 \
  --port 8000 \
  --reload \
  --reload-dir "$ROOT_DIR/services/api" \
  --reload-dir "$ROOT_DIR/services/pdf_engine" &
API_PID=$!

trap 'kill "$API_PID" 2>/dev/null || true' EXIT

echo "Starting PDFX Core Vite frontend on http://localhost:5173 ..."
npm --prefix "$ROOT_DIR/apps/web" run dev
