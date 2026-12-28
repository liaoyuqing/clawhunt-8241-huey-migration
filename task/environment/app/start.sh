#!/bin/bash
# Compose entry: seed the working SQLite DB if needed, then serve the API.
set -e
cd /app
if [ ! -f data/memberhub.db ]; then cp data/seed.sqlite data/memberhub.db; fi
exec uvicorn memberhub.main:app --host 0.0.0.0 --port 8000
