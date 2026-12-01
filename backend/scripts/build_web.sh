#!/bin/sh
# Run from the repository root in Render's native Python environment.
set -eu
python -m pip install --disable-pip-version-check -r backend/requirements.txt
npm --prefix frontend ci --include=dev
VITE_DEMO=false npm --prefix frontend run build
