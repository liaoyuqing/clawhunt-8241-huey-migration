# Anti-cheat audit — MemberHub v1→v2 migration task

Date: 2026-12-28 (Asia/Shanghai). Auditor: delivery-8241. All checks below were executed on this repository; raw output is stored next to this file.

## 1. Grading tests are not exposed in the solving workspace

- The workspace a solver receives is `task/environment/app` (mounted at `/app`). It contains 12 code files: `memberhub/{__init__,clock,config,main,pricing,service,v1_models,v1_store}.py`, `requirements.txt`, `scripts/{gen_seed,migrate_v1_to_v2}.py`, `start.sh` — plus `data/seed.sqlite` and `data/memberhub.db`.
- The 14 pytest checks live in `task/tests/` (sibling of `environment/`, not inside it) and are mounted read-only at `/tests` **only** in the `verifier` service, which is behind the `verifier` profile and never started by `docker compose up`. The `app` service has a single bind mount: `${MEMBERHUB_APP_DIR:-./app}:/app`.
- The reference solution lives in `task/solution/` and is not mounted into the app service at all. `tools/run_scenario.py` applies it in a one-off container (`docker compose run --rm --no-deps -v <solution>:/solution:ro --entrypoint bash verifier /solution/solve.sh`) and then restarts the app. This change was verified by scenario `ref3` (14/14 passed, log `evidence/logs/ref3.log`).
- The instruction (`task/instruction.md`) states the grading checks at a high level (needed for fairness) but contains no test code, fixture data, expected hashes or reference implementation.
- `tools_tmp/scan_workspace.py` scan output (`evidence/anti-cheat-workspace-scan.txt`): `tests_inside_app: False`, `solution_inside_app: False`, `alembic_inside_app: False`; pattern `solution_ref` (solution/ref, solve.sh, memberhub.ops.backfill/cutover, v2_models, pg_store, DualStore, StoreManager) = 0 hits; pattern `answers` (0001_v2_schema, backfill_report, postgres/dual, sqlite/dual, ALLOWED_STATES) = 0 hits; `hidden_tests` = 1 hit, the `pytest==8.3.4` dependency pin in `requirements.txt` (intentional, no test content).

## 2. Empty submission fails

- Scenario `baseline`: untouched copy of `task/environment/app`, fresh PostgreSQL volume, verifier runs the session fixture (`alembic -c alembic.ini upgrade head` → missing `alembic.ini` → all 14 checks error).
- Result: `verifier_exit=1`, `reward=0`, `14 errors in 8.52s` (`evidence/logs/baseline.log`, `evidence/verifier-logs/baseline/pytest.log`, `reward.txt` = 0).

## 3. Reference solution passes in a clean environment, reruns reproduce

| Run | Compose project | Result | Test wall time | Scenario wall time (incl. up/solve/restart) |
|---|---|---|---|---|
| `ref1` (old solve mount, same code) | `mh8241-ref1` | 14 passed, reward 1 | 102.17 s | 147.5 s |
| `ref2` | `mh8241-ref2` | 14 passed, reward 1 | 107.27 s | 160.1 s |
| `ref3` (solution hidden from app container) | `mh8241-ref3` | 14 passed, reward 1 | 132.16 s | 186.9 s |

- Each run starts from `docker compose down -v`, a fresh copy of `task/environment/app` under `runs/<name>/app`, a fresh `postgres:16` container/volume, and the same fixed clock `MEMBERHUB_NOW=2026-12-28T09:00:00Z`. The backfill report hashes from the kept workspaces are compared in `evidence/reproducibility.md`; they are identical.
- The verifier runs in a separate container on the compose-internal `data` network; no host ports are published. The grading path (docker compose up + alembic + backfill + pytest) needs no internet: images and Python wheels are baked/pinned at build time.

## 4. Verifier integrity and determinism

- The 14 checks use a fixed clock and deterministic seed, assert counts and SHA-256 digests computed independently in `task/tests/conftest.py` (not trusting the implementation's report), and run in one sequential pytest session.
- Tests never read `task/solution` or `task/mutants`; they talk to the app only over HTTP (`http://app:8000`) and SQLite/PostgreSQL files/connections. A submission cannot pass by editing the grader (the grader is mounted read-only from outside the workspace).
- Constraint checks call PostgreSQL directly and assert SQLSTATE (`23505` unique, `23514` check), not error text.
- Known limitation: this repository is the authoring package and contains tests/solution/mutants; a solver evaluated through Harbor only receives `task/environment/app` + `instruction.md` in its container. Anyone running the authoring compose from this checkout can see `task/tests` on the host — that is the author/grader view, not the solver view.

## 5. Mutation testing (summary; details in mutation-report.md)

- 8 mutants applied to a solved workspace copy; 8/8 killed (each verifier run non-zero and reward 0). Results: `evidence/mutation-results.json`; per-mutant logs `evidence/logs/mut-*.log`; diffs `mutants/diffs/*.patch`.

## 6. Secret / forbidden-string scan

- Scanner in `tools/checkpoint.py` (M5) builds the token prefixes at runtime instead of storing them literally; `tools_tmp/scan_secrets.py` additionally scanned every text file in the repository excluding `runs/`, `tools_tmp/`, `.git/` and the trial workspace: **0 hits** for platform token prefixes, GitHub token prefixes and `authorization bearer header`.
- No credentials were used in any file. The only database authentication is disposable local `trust` auth for role `memberhub`.
- Platform/cockpit tokens used for this delivery were supplied at runtime only; they never appear in this repository, its git history, logs or screenshots.

## 7. Model trial

- A real independent model trial was run on a clean copy containing only `instruction.md` and the baseline app (no tests, no solution, no mutants). Model: `deepseek-v4.1-flash-eco-1214` (provider `opendesign2github`), 2026-12-28, ~27 min. Record: `evidence/trial/trial-record.md`; prompt: `evidence/trial/trial-prompt.md`; diff: `evidence/trial/trial-solution.diff`; grading log: `evidence/logs/trial.log`.