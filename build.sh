#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if command -v python >/dev/null 2>&1; then
    PYTHON="python"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON="python3"
else
    echo "Error: Python interpreter not found." >&2
    exit 1
fi

echo "==> Installing dependencies from requirements.txt..."
"$PYTHON" -m pip install --upgrade pip
"$PYTHON" -m pip install -r requirements.txt

if [ -z "${DATABASE_URL:-}" ] && [ ! -f ".env" ]; then
    echo "Error: DATABASE_URL is not set and no .env file was found." >&2
    exit 1
fi

echo "==> Running Alembic database migrations..."
"$PYTHON" -m alembic upgrade head

echo "==> Build and migrations completed successfully."
