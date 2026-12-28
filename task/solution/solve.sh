#!/usr/bin/env bash
# Reference solution: install the PostgreSQL storage upgrade + migration tooling.
set -euo pipefail
APP_DIR="${APP_DIR:-/app}"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
cp -r "$SRC_DIR/ref/." "$APP_DIR/"
cd "$APP_DIR"
python -c "import huey; from huey import PostgresHuey; from huey.migration import open_storage; print('postgres storage + migration tooling installed', huey.__version__)"
echo "reference solution installed"
