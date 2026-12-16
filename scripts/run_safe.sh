#!/bin/sh
# Runs the repository security scan before starting the FastAPI server.
set -eu

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
python3 "$REPO_ROOT/scripts/security_check.py" --working-tree

if [ -x "$REPO_ROOT/.venv/bin/uvicorn" ]; then
    exec "$REPO_ROOT/.venv/bin/uvicorn" main:app "$@"
else
    exec uvicorn main:app "$@"
fi
