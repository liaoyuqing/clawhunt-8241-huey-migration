#!/usr/bin/env python3
"""Host-side scenario runner for the MemberHub task (standard library + Docker only).

Modes: baseline | reference | mutant | app. Every scenario gets a fresh PostgreSQL
database volume and a fresh copy of the baseline workspace (except mode 'app').
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_DIR = ROOT / "task" / "environment"
SOLUTION_DIR = ROOT / "task" / "solution"
COMPOSE_FILE = ENV_DIR / "docker-compose.yaml"
MUTANTS_DIR = ROOT / "mutants"


def run(cmd, env=None, cwd=None, check=True, capture=True):
    proc = subprocess.run(cmd, cwd=cwd or str(ROOT), env=env, capture_output=capture, text=True)
    if check and proc.returncode != 0:
        sys.stderr.write(f"command failed ({proc.returncode}): {' '.join(cmd)}\n")
        if capture:
            sys.stderr.write((proc.stdout or "")[-2000:] + "\n" + (proc.stderr or "")[-5000:] + "\n")
        raise SystemExit(1)
    return proc


def apply_mutant(app_dir: Path, mutant_name: str) -> dict:
    spec_all = json.loads((MUTANTS_DIR / "mutants.json").read_text(encoding="utf-8"))
    spec = spec_all["mutants"][mutant_name]
    target = app_dir / spec["file"]
    before = target.read_text(encoding="utf-8")
    assert spec["old"] in before, f"mutant {mutant_name}: anchor not found in {spec['file']}"
    after = before.replace(spec["old"], spec["new"], 1)
    assert after != before
    target.write_text(after, encoding="utf-8")
    diffs_dir = MUTANTS_DIR / "diffs"
    diffs_dir.mkdir(parents=True, exist_ok=True)
    diff = "".join(difflib.unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True),
        fromfile=f"a/{spec['file']}", tofile=f"b/{spec['file']}",
    ))
    (diffs_dir / f"{mutant_name}.patch").write_text(diff, encoding="utf-8")
    return spec


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    parser.add_argument("--mode", choices=["baseline", "reference", "mutant", "app"], required=True)
    parser.add_argument("--mutant", default=None)
    parser.add_argument("--app-dir", default=None)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--skip-build", action="store_true")
    args = parser.parse_args()

    if args.mode == "mutant" and not args.mutant:
        raise SystemExit("--mutant is required")
    if args.mode == "app" and not args.app_dir:
        raise SystemExit("--app-dir is required")

    work = ROOT / "runs" / args.name
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    app_dir = work / "app"
    if args.mode == "app":
        app_dir = Path(args.app_dir).resolve()
    else:
        shutil.copytree(ENV_DIR / "app", app_dir)

    project = "mh8241-" + re.sub(r"[^a-z0-9_-]", "-", args.name.lower())
    env = dict(os.environ)
    env["MEMBERHUB_APP_DIR"] = str(app_dir).replace("\\", "/")
    env["MEMBERHUB_SOLUTION_DIR"] = str(SOLUTION_DIR).replace("\\", "/")
    env["MEMBERHUB_RUN_ID"] = args.name
    compose = ["docker", "compose", "-f", str(COMPOSE_FILE), "-p", project]

    log_dir = ROOT / "evidence" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    transcript: list[str] = []
    started = time.time()

    def note(line: str) -> None:
        print(line, flush=True)
        transcript.append(line)

    rc = 3
    try:
        run(compose + ["down", "-v", "--remove-orphans"], env=env, check=False)
        if not args.skip_build:
            note("$ " + " ".join(compose + ["build"]))
            build = run(compose + ["build"], env=env)
            transcript.extend((build.stdout or "").splitlines()[-15:])
        note("$ " + " ".join(compose + ["up", "-d", "--wait"]))
        up = run(compose + ["up", "-d", "--wait"], env=env)
        transcript.extend((up.stdout or "").splitlines()[-10:])

        if args.mode in ("reference", "mutant"):
            note("$ docker compose run --rm --no-deps -T -v <solution>:/solution:ro --entrypoint bash verifier /solution/solve.sh")
            solved = run(compose + ["run", "--rm", "--no-deps", "-T", "-v", str(SOLUTION_DIR) + ":/solution:ro", "--entrypoint", "bash", "verifier", "/solution/solve.sh"], env=env)
            transcript.extend(((solved.stdout or "") + (solved.stderr or "")).splitlines())
            note("$ docker compose restart app (reload the new code)")
            run(compose + ["restart", "app"], env=env)
            run(compose + ["up", "-d", "--wait"], env=env)
        if args.mode == "mutant":
            note(f"$ apply mutant {args.mutant}")
            spec = apply_mutant(app_dir, args.mutant)
            transcript.append(json.dumps({"mutant": args.mutant, "file": spec["file"], "description": spec["description"]}))
            if spec.get("restart"):
                run(compose + ["restart", "app"], env=env)
                run(compose + ["up", "-d", "--wait"], env=env)
                time.sleep(1)

        note("$ docker compose run --rm --no-deps -T verifier")
        verifier = run(compose + ["run", "--rm", "--no-deps", "-T", "verifier"], env=env, check=False)
        output = (verifier.stdout or "") + (verifier.stderr or "")
        transcript.extend(output.splitlines())
        rc = verifier.returncode
        reward_path = ROOT / "evidence" / "verifier-logs" / args.name / "reward.txt"
        reward = reward_path.read_text(encoding="utf-8").strip() if reward_path.exists() else "?"
        summary = [line for line in output.splitlines() if re.search(r"(\d+ (passed|failed|errors?)|REWARD=)", line)]
        note(f"verifier_exit={rc} reward={reward}")
        for line in summary[-6:]:
            note(line)
        meta = {
            "name": args.name, "mode": args.mode, "mutant": args.mutant,
            "verifier_exit": rc, "reward": reward, "elapsed_sec": round(time.time() - started, 1),
            "app_dir": str(app_dir),
        }
        (log_dir / f"{args.name}.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        note(json.dumps(meta))
        return 0 if (args.mode == "baseline" and rc != 0) or (args.mode in ("reference", "mutant", "app") and rc == 0) else (2 if rc == 0 else 1)
    finally:
        (log_dir / f"{args.name}.log").write_text("\n".join(transcript) + "\n", encoding="utf-8")
        if not args.keep:
            run(compose + ["down", "-v", "--remove-orphans"], env=env, check=False)


if __name__ == "__main__":
    raise SystemExit(main())