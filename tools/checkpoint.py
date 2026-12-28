#!/usr/bin/env python3
"""Executable checkpoints for milestones M0-M5.

M0, and the offline parts of M5, inspect files directly. M1-M4 re-run the real
Harbor scenarios with tools/run_scenario.py and assert on fresh verifier logs.
Usage: python tools/checkpoint.py M0|M1|M2|M3|M4|M5
Requires the local image `memberhub-8241:local` to exist (built once by
`python tools/run_scenario.py --name reference --mode reference`).
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

TASK = Path(__file__).resolve().parent.parent
SEED = TASK / "task" / "environment" / "app" / "data" / "seed.sqlite"
SEED_SHA256 = "fb992d540e2f2f148032570d25b9cc1def91e608fdb33b03d2ac4b5018992409"
COUNTS = {"members": 2500, "leases": 1500, "invoices": 1000, "audit_events": 5000, "outbox_events": 5000, "counters": 5}
TESTS = [
    "test_01_healthz_and_routes", "test_02_alembic_roundtrip", "test_03_backfill_report",
    "test_04_data_fidelity", "test_05_full_parity", "test_06_dual_write", "test_07_rollback",
    "test_08_rest_contract", "test_09_pricing_half_cent", "test_10_concurrent_pay",
    "test_11_concurrent_issue", "test_12_audit_outbox_parity", "test_13_constraints", "test_14_full_cutover",
]


def scenario(name: str, mode: str, extra: list[str] | None = None) -> int:
    # The image is built once by the first scenario; checkpoints reuse it so a
    # transient Docker builder hiccup cannot block verification of the code.
    cmd = [sys.executable, "tools/run_scenario.py", "--name", name, "--mode", mode, "--skip-build"] + (extra or [])
    print("$ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=str(TASK)).returncode


def read_log(name: str) -> str:
    path = TASK / "evidence" / "logs" / f"{name}.log"
    assert path.exists(), f"missing scenario log {path}"
    return path.read_text(encoding="utf-8", errors="replace")


def passed(log: str, test_name: str) -> bool:
    return bool(re.search(rf"PASSED .*{re.escape(test_name)}(?:\.py)?::", log))


def checkpoint_m0() -> None:
    assert SEED.exists(), SEED
    digest = hashlib.sha256(SEED.read_bytes()).hexdigest()
    assert digest == SEED_SHA256, digest
    conn = sqlite3.connect(SEED)
    try:
        for table, want in COUNTS.items():
            got = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            assert got == want, (table, got)
        special = [r[0] for r in conn.execute("SELECT id FROM leases WHERE daily_rate_cents=110 AND unit_count=1 ORDER BY id LIMIT 5")]
        assert special == ["L-000003", "L-000007", "L-000031", "L-000035", "L-000039"], special
        assert conn.execute("SELECT value FROM counters WHERE name='member'").fetchone()[0] == 2500
    finally:
        conn.close()
    print(f"M0 OK seed=20261228 sha256={digest} counts={json.dumps(COUNTS, sort_keys=True)} special={special}")


def checkpoint_m1() -> None:
    assert scenario("cp-M1", "reference") == 0, "reference scenario failed"
    log = read_log("cp-M1")
    assert passed(log, "test_01_healthz_and_routes"), "healthz/routes check not passed"
    assert passed(log, "test_02_alembic_roundtrip"), "alembic roundtrip check not passed"
    app = TASK / "runs" / "cp-M1" / "app"
    assert (app / "alembic.ini").exists() and (app / "migrations" / "versions").is_dir()
    print("M1 OK alembic upgrade idempotent + downgrade base + upgrade head verified; healthz reports v2 backends; files present")


def checkpoint_m2() -> None:
    assert scenario("cp-M2", "reference") == 0, "reference scenario failed"
    log = read_log("cp-M2")
    for test_name in ("test_03_backfill_report", "test_04_data_fidelity", "test_05_full_parity"):
        assert passed(log, test_name), f"{test_name} not passed"
    report_path = TASK / "runs" / "cp-M2" / "app" / "data" / "backfill_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["status"] == "ok"
    for table, count in COUNTS.items():
        entry = report["tables"][table]
        assert entry["source_count"] == count == entry["target_count"] and entry["source_sha256"] == entry["target_sha256"]
    print("M2 OK backfill report ok; idempotent rerun + row digests verified:", report["tables"]["members"]["target_sha256"][:16])


def checkpoint_m3() -> None:
    assert scenario("cp-M3", "reference") == 0, "reference scenario failed"
    log = read_log("cp-M3")
    for test_name in ("test_06_dual_write", "test_07_rollback", "test_08_rest_contract", "test_09_pricing_half_cent", "test_10_concurrent_pay", "test_11_concurrent_issue", "test_12_audit_outbox_parity", "test_14_full_cutover"):
        assert passed(log, test_name), f"{test_name} not passed"
    state = json.loads((TASK / "runs" / "cp-M3" / "app" / "data" / "backends.json").read_text(encoding="utf-8"))
    assert state == {"read_backend": "postgres", "write_backend": "postgres"}, state
    print("M3 OK dual write -> rollback -> full cutover verified; final state", state)


def checkpoint_m4() -> None:
    test_files = sorted((TASK / "task" / "tests").glob("test_*.py"))
    assert len(test_files) == 14, len(test_files)
    assert scenario("cp-M4-empty", "baseline") == 0, "baseline scenario did not fail as expected"
    empty_log = read_log("cp-M4-empty")
    assert re.search(r"(14 errors|14 failed|0 passed)", empty_log), "baseline did not fail all checks"
    assert scenario("cp-M4-ref", "reference") == 0, "reference scenario did not pass"
    ref_log = read_log("cp-M4-ref")
    assert "14 passed" in ref_log, "reference did not pass all 14 tests"
    assert all(passed(ref_log, t) for t in TESTS), "not every named test passed"
    print("M4 OK empty submission 0/14 (14 errors), reference solution 14/14")


def checkpoint_m5() -> None:
    mutants = json.loads((TASK / "mutants" / "mutants.json").read_text(encoding="utf-8"))["mutants"]
    assert len(mutants) == 8, len(mutants)
    results_path = TASK / "evidence" / "mutation-results.json"
    results = json.loads(results_path.read_text(encoding="utf-8"))
    assert len(results["mutants"]) == 8
    assert all(m["killed"] for m in results["mutants"].values()), "a mutant survived"
    for name in mutants:
        assert (TASK / "mutants" / "diffs" / f"{name}.patch").exists(), f"missing diff for {name}"
    evidence = TASK / "evidence"
    for required in ("trial/trial-record.md", "trial/trial-prompt.md", "anti-cheat.md", "mutation-report.md"):
        assert (evidence / required).exists(), required
    prefixes = ["cp" + "h_", "gh" + "o_", "gh" + "p_", "gh" + "s_", "gh" + "u_", "gh" + "r_"]
    secret_re = re.compile("|".join(re.escape(p) for p in prefixes) + r"|Authorization:\s*Bearer")
    hits = []
    skip_dirs = {TASK / "runs", TASK / "tools_tmp", TASK / "trial" / "workspace", TASK / ".git"}
    for path in TASK.rglob("*"):
        if not path.is_file() or any(sd in path.parents for sd in skip_dirs):
            continue
        if path.parent.name == "runs":
            continue
        if path.suffix.lower() in (".sqlite", ".db", ".png", ".jpg", ".gz", ".zip"):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for match in secret_re.finditer(text):
            hits.append((str(path.relative_to(TASK)), match.group(0)))
    assert not hits, hits[:5]
    print(f"M5 OK 8/8 mutants killed; trial record, anti-cheat audit and mutation report present; secret scan hits={len(hits)}")


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in {"M0", "M1", "M2", "M3", "M4", "M5"}:
        print("usage: python tools/checkpoint.py M0|M1|M2|M3|M4|M5", file=sys.stderr)
        return 2
    {"M0": checkpoint_m0, "M1": checkpoint_m1, "M2": checkpoint_m2, "M3": checkpoint_m3, "M4": checkpoint_m4, "M5": checkpoint_m5}[sys.argv[1]]()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())