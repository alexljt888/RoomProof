#!/bin/sh
# Migrations are a separate explicit pre-deploy command, never worker startup.
set -eu
: "${PORT:?PORT is required}"
exec python -m uvicorn backend.app.production:create_app --factory \
  --host 0.0.0.0 --port "$PORT" --workers 1 --no-access-log
