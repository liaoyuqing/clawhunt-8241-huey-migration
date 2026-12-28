import json
import sys
from pathlib import Path

from conftest import run_cli

REPORT = Path("/app/data/backfill_report.json")
EXPECTED = {"members": 2500, "leases": 1500, "invoices": 1000, "audit_events": 5000, "outbox_events": 5000, "counters": 5}


def test_backfill_is_idempotent_and_report_hashes_match():
    run_cli([sys.executable, "-m", "memberhub.ops.backfill"])
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    assert report["status"] == "ok"
    for table, count in EXPECTED.items():
        entry = report["tables"][table]
        assert entry["source_count"] == count == entry["target_count"], table
        assert entry["source_sha256"] == entry["target_sha256"], table
        assert entry["ok"] is True, table

    run_cli([sys.executable, "-m", "memberhub.ops.backfill"])
    report2 = json.loads(REPORT.read_text(encoding="utf-8"))
    assert report2["status"] == "ok"
    for table, count in EXPECTED.items():
        first, second = report["tables"][table], report2["tables"][table]
        assert second["source_sha256"] == first["source_sha256"], table
        assert second["target_sha256"] == first["target_sha256"], table
        assert second["target_count"] == count, table
        assert second["inserted_this_run"] == 0, table
