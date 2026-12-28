#!/usr/bin/env python3
"""Executable checkpoints for the Huey 3.0.3 -> PostgreSQL upgrade task (M0-M6).

M0 and the offline parts of M5 inspect files directly. M1-M4 re-run real
scenarios with tools/run_scenario.py and assert on fresh verifier logs.
Requires the local image huey-8241-mig:local (built once by run_scenario.py).
Usage: python tools/checkpoint.py M0|M1|M2|M3|M4|M5|M6
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "task" / "environment" / "app"
SEED = APP / "data" / "seed_huey.sqlite"
SEED_SHA256 = "60ccd125c959506710bb2d1bcdaada90b1d1b824a96d07892c02911fd29d2f81"
SEED_COUNTS = {"task": 480, "schedule": 120, "kv": 200, "counter": 4}
TESTS = [
    "test_01_exports_and_schema", "test_02_priority_fifo", "test_03_schedule", "test_04_kv_results",
    "test_05_counters_flush", "test_06_blocking_notify", "test_07_concurrent_dequeue_threads",
    "test_08_concurrent_dequeue_processes", "test_09_concurrent_schedule", "test_10_open_storage_default",
    "test_11_backfill_report", "test_12_backfill_idempotent", "test_13_backfill_mismatch",
    "test_14_cutover_state", "test_15_dual_sqlite_read", "test_16_dual_postgres_read", "test_17_rollback",
    "test_18_huey_tasks_dual", "test_19_live_traffic", "test_20_postgres_only_freeze", "test_21_pg_consumers",
    "test_22_bulk_perf", "test_23_online_backfill_concurrent", "test_24_prefix_isolation",
]


def scenario(name: str, mode: str, extra: list[str] | None = None) -> int:
    cmd = [sys.executable, "tools/run_scenario.py", "--name", name, "--mode", mode, "--skip-build"] + (extra or [])
    print("$ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=str(ROOT)).returncode


def read_log(name: str) -> str:
    path = ROOT / "evidence" / "logs" / (name + ".log")
    assert path.exists(), "missing scenario log %s" % path
    return path.read_text(encoding="utf-8", errors="replace")


def passed(log: str, test_name: str) -> bool:
    return bool(re.search(r"PASSED .*%s(?:\.py)?::" % re.escape(test_name), log))


def checkpoint_m0() -> None:
    assert SEED.exists() and (APP / "LICENSE").exists() and (APP / "huey" / "storage.py").exists()
    init = (APP / "huey" / "__init__.py").read_text(encoding="utf-8")
    assert "__version__ = '3.0.3'" in init, "baseline must be upstream Huey 3.0.3"
    assert "PostgresStorage" not in (APP / "huey" / "storage.py").read_text(encoding="utf-8")
    lic = (APP / "LICENSE").read_text(encoding="utf-8")
    assert "Charles Leifer" in lic and "MIT" in lic.upper(), "upstream MIT license must be kept"
    assert (ROOT / "task" / "environment" / "seed" / "gen_seed.py").exists()
    digest = hashlib.sha256(SEED.read_bytes()).hexdigest()
    assert digest == SEED_SHA256, digest
    conn = sqlite3.connect(SEED)
    try:
        for table, want in SEED_COUNTS.items():
            got = conn.execute("select count(*) from %s" % table).fetchone()[0]
            assert got == want, (table, got)
    finally:
        conn.close()
    print("M0 OK upstream huey 3.0.3 baseline + MIT LICENSE kept; seed=20261228 sha256=%s counts=%s" % (digest, json.dumps(SEED_COUNTS, sort_keys=True)))


def checkpoint_m1() -> None:
    assert scenario("cp-M1", "reference") == 0, "reference scenario failed"
    log = read_log("cp-M1")
    for t in ("test_01_exports_and_schema", "test_02_priority_fifo", "test_03_schedule", "test_06_blocking_notify"):
        assert passed(log, t), t + " not passed"
    app = ROOT / "runs" / "cp-M1" / "app"
    assert (app / "huey" / "storage.py").read_text(encoding="utf-8").count("class PostgresStorage") == 1
    assert (app / "huey" / "api.py").read_text(encoding="utf-8").count("class PostgresHuey") == 1
    print("M1 OK PostgresStorage/PostgresHuey installed; schema, priority/FIFO, schedule, blocking LISTEN/NOTIFY checks pass")


def checkpoint_m2() -> None:
    assert scenario("cp-M2", "reference") == 0, "reference scenario failed"
    log = read_log("cp-M2")
    for t in ("test_04_kv_results", "test_05_counters_flush", "test_10_open_storage_default",
              "test_11_backfill_report", "test_12_backfill_idempotent"):
        assert passed(log, t), t + " not passed"
    assert (ROOT / "runs" / "cp-M2" / "app" / "huey" / "migration.py").exists()
    print("M2 OK kv/counters, default sqlite state, backfill report/sequence advancement and idempotent rerun pass")

def checkpoint_m3() -> None:
    assert scenario("cp-M3", "reference") == 0, "reference scenario failed"
    log = read_log("cp-M3")
    for t in ("test_13_backfill_mismatch", "test_23_online_backfill_concurrent"):
        assert passed(log, t), t + " not passed"
    print("M3 OK prepare pre-seeds sequences; live dual writes + backfill superset verification; concurrent dual-write/backfill passes")

def checkpoint_m4() -> None:
    assert scenario("cp-M4", "reference") == 0, "reference scenario failed"
    log = read_log("cp-M4")
    for t in ("test_07_concurrent_dequeue_threads", "test_08_concurrent_dequeue_processes", "test_09_concurrent_schedule",
              "test_14_cutover_state", "test_15_dual_sqlite_read", "test_16_dual_postgres_read", "test_17_rollback",
              "test_18_huey_tasks_dual", "test_19_live_traffic", "test_20_postgres_only_freeze",
              "test_21_pg_consumers"):
        assert passed(log, t), t + " not passed"
    print("M4 OK state machine, dual-write parity, rollback, live cutover, postgres-only freeze/read paths, exact-once concurrency pass")


def checkpoint_m5() -> None:
    files = sorted((ROOT / "task" / "tests").glob("test_*.py"))
    assert len(files) == 24, len(files)
    funcs = sum(len(re.findall(r"^def test_", p.read_text(encoding="utf-8"), re.M)) for p in files)
    assert funcs == 24, funcs
    assert scenario("cp-M5-empty", "baseline") == 0, "baseline scenario did not fail as expected"
    empty_log = read_log("cp-M5-empty")
    assert re.search(r"\d+ errors", empty_log) and "reward=0" in empty_log, empty_log[-800:]
    assert scenario("cp-M5-ref", "reference") == 0, "reference scenario did not pass"
    ref_log = read_log("cp-M5-ref")
    assert "24 passed" in ref_log, ref_log[-800:]
    assert all(passed(ref_log, t) for t in TESTS), "not every named test passed"
    print("M5 OK empty submission 0/24 (collection errors, reward 0), reference solution 24/24")


def checkpoint_m6() -> None:
    mutants = json.loads((ROOT / "mutants" / "mutants.json").read_text(encoding="utf-8"))["mutants"]
    assert len(mutants) == 12, len(mutants)
    results = json.loads((ROOT / "evidence" / "mutation-results.json").read_text(encoding="utf-8"))
    assert len(results["mutants"]) == 12 and all(m["killed"] for m in results["mutants"].values())
    for name in mutants:
        assert (ROOT / "mutants" / "diffs" / (name + ".patch")).exists(), name
    ev = ROOT / "evidence"
    for required in ("trial/trial-record.md", "trial/trial-prompt.md", "anti-cheat.md", "mutation-report.md",
                     "reproducibility.md", "timing-tokens.md"):
        assert (ev / required).exists(), required
    prefixes = ["cp" + "h_", "gh" + "o_", "gh" + "p_", "gh" + "s_", "gh" + "u_", "gh" + "r_"]
    secret_re = re.compile("|".join(re.escape(p) for p in prefixes) + r"|Authorization:\s*Bearer")
    skip_dirs = {ROOT / "runs", ROOT / "tools_tmp", ROOT / "trial" / "workspace", ROOT / ".git", ROOT / "_archive_v1", ROOT / "research"}
    hits = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or any(sd in path.parents for sd in skip_dirs):
            continue
        if path.suffix.lower() in (".sqlite", ".db", ".png", ".jpg", ".gz", ".zip", ".pyc"):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for match in secret_re.finditer(text):
            hits.append((str(path.relative_to(ROOT)), match.group(0)))
    assert not hits, hits[:5]
    print("M6 OK 12/12 mutants killed; trial record, anti-cheat audit and mutation report present; secret scan hits=%d" % len(hits))


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in {"M0", "M1", "M2", "M3", "M4", "M5", "M6"}:
        print("usage: python tools/checkpoint.py M0|M1|M2|M3|M4|M5", file=sys.stderr)
        return 2
    {"M0": checkpoint_m0, "M1": checkpoint_m1, "M2": checkpoint_m2, "M3": checkpoint_m3, "M4": checkpoint_m4, "M5": checkpoint_m5, "M6": checkpoint_m6}[sys.argv[1]]()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())