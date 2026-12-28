#!/bin/bash
# Harbor verifier entry point: runs the hidden pytest checks against the workspace at /app.
set -uo pipefail
LOG_DIR="${VERIFIER_LOG_DIR:-/logs/verifier}"
mkdir -p "$LOG_DIR" 2>/dev/null || true
cd /app
python -m pytest -q -rA -p no:cacheprovider /tests 2>&1 | tee "$LOG_DIR/pytest.log"
rc=${PIPESTATUS[0]}
if [ "$rc" -eq 0 ]; then echo 1 > "$LOG_DIR/reward.txt"; else echo 0 > "$LOG_DIR/reward.txt"; fi
echo "REWARD=$(cat "$LOG_DIR/reward.txt" 2>/dev/null || echo 0)"
exit $rc
