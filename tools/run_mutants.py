#!/usr/bin/env python3
"""Run the 8 mutants through tools/run_scenario.py and build evidence/mutation-results.json."""
from __future__ import annotations
import json, re, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = json.loads((ROOT / "mutants" / "mutants.json").read_text(encoding="utf-8"))["mutants"]
results = {"schema": "mutation-results-v1", "killed": 0, "survived": 0, "mutants": {}}
for name, meta in spec.items():
    scenario = f"mut-{name}"
    started = time.time()
    proc = subprocess.run([sys.executable, "tools/run_scenario.py", "--name", scenario, "--mode", "mutant", "--mutant", name, "--skip-build"], cwd=str(ROOT))
    log = (ROOT / "evidence" / "logs" / f"{scenario}.log").read_text(encoding="utf-8", errors="replace")
    pytest_log_path = ROOT / "evidence" / "verifier-logs" / scenario / "pytest.log"
    pytest_log = pytest_log_path.read_text(encoding="utf-8", errors="replace") if pytest_log_path.exists() else ""
    reward_path = ROOT / "evidence" / "verifier-logs" / scenario / "reward.txt"
    reward = reward_path.read_text(encoding="utf-8").strip() if reward_path.exists() else "?"
    failed_tests = sorted(set(re.findall(r"FAILED \.\./tests/([A-Za-z0-9_]+\.py)::", pytest_log)))
    summary = [l for l in pytest_log.splitlines() if re.search(r"\d+ (passed|failed|errors?)", l)]
    errors = re.findall(r"(\d+) errors?", pytest_log)
    meta_file = ROOT / "evidence" / "logs" / f"{scenario}.json"
    meta_obj = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
    verifier_exit = meta_obj.get("verifier_exit", 1)
    killed = (reward == "0") and (verifier_exit != 0)
    entry = {
        "file": meta["file"], "description": meta["description"],
        "expected_killer": meta["expected_killer"], "scenario": scenario,
        "harness_exit": proc.returncode, "reward": reward,
        "killed": killed, "failed_tests": failed_tests,
        "setup_errors": int(errors[0]) if errors else 0,
        "pytest_summary": summary[-1] if summary else "",
        "elapsed_sec": round(time.time() - started, 1),
    }
    results["mutants"][name] = entry
    results["killed" if killed else "survived"] += 1
    print(name, "KILLED" if killed else "SURVIVED", entry["pytest_summary"], failed_tests[:3], flush=True)

(ROOT / "evidence" / "mutation-results.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
print(json.dumps({"killed": results["killed"], "survived": results["survived"]}))
raise SystemExit(0 if results["survived"] == 0 else 1)