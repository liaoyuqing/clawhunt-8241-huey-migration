#!/usr/bin/env bash
# Reference solution: install the v2 code, migrate the schema, backfill, and
# leave the system in the postgres/dual state (safe rollback still possible).
set -euo pipefail
APP_DIR="${APP_DIR:-/app}"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
cp -r "$SRC_DIR/ref/." "$APP_DIR/"
cd "$APP_DIR"
alembic -c alembic.ini upgrade head
python -m memberhub.ops.backfill
python -m memberhub.ops.cutover --read postgres --write dual
echo "reference solution installed; state=postgres/dual"
