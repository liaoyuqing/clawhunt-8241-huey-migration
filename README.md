# 8241 — MemberHub v1→v2 migration (Harbor task)

Deliverable repository for ClawHunt pid 8241: a self-contained Harbor task where the agent must migrate a FastAPI + SQLAlchemy membership back office from SQLite to PostgreSQL 16 — typed Alembic schema, idempotent verified backfill, dual-write cutover/rollback, and concurrency-safe invoice issue/pay — with the 12 HTTP routes and all pricing semantics preserved.

## Repository layout

```
task/                     Harbor task (copy this directory into a Harbor task registry)
  task.toml               task config (verifier 1200s, agent 14400s, 2 CPU / 4 GB, no internet)
  instruction.md          the task statement given to the solving agent
  environment/            build context: Dockerfile (python 3.11 + PostgreSQL 16), docker-compose.yaml, entrypoint.sh, app/ (v1 baseline + seed data)
  solution/solve.sh       reference solution entry: copies solution/ref, alembic upgrade head, backfill, cutover postgres/dual
  tests/                  14 pytest checks + test.sh (verifier; writes /logs/verifier/reward.txt)
milestones.md, deps.json  M0–M5 milestones, Mermaid/adjacency dependency graph, parallel groups, checkpoint commands
tools/run_scenario.py     host runner: fresh workspace copy + fresh PostgreSQL volume, solve/mutate/grade, logs to evidence/
tools/checkpoint.py       executable checkpoints M0–M5
mutants/                  8 mutant definitions + generated unified diffs + report
evidence/                 real logs: baseline, reference ×2, mutants ×8, model trial, anti-cheat, checkpoints, timing
sources.csv, sources-and-licenses.md   provenance and licensing
REVIEW.md, HANDOFF.md, assets.json, 8241-v1.md   delivery hand-off files
```

## Quick start (host with Docker Desktop)

```powershell
# from the repository root
python tools\run_scenario.py --name reference --mode reference     # 14/14 passed, reward 1
python tools\run_scenario.py --name baseline  --mode baseline      # 0/14, reward 0 (empty submission fails)
python tools\checkpoint.py M4                                     # re-runs both scenarios and asserts the above
```

Each scenario builds `memberhub-8241:local` once (python:3.11-slim-bookworm pinned by digest + PGDG PostgreSQL 16 + pinned requirement wheels, so grading itself needs no network), copies `task/environment/app` into `runs/<name>/app`, starts a fresh `postgres:16` container (digest pinned), applies `solution/solve.sh` when requested, restarts the app, and runs the hidden tests in a separate `verifier` container that mounts the workspace at `/app` and `task/tests` read-only at `/tests`. Logs and `reward.txt` are written under `evidence/`.

Inside a Harbor runner, `tests/test.sh` is the verifier entry; it runs `pytest -q -rA /tests` in `/tests`' image and writes `1`/`0` to `/logs/verifier/reward.txt`. If Docker is not available the task can still run in the single image: the entrypoint starts an in-image PostgreSQL 16 cluster when `MEMBERHUB_INTERNAL_PG=1` and the instruction documents the commands.

## What the grader checks (14 tests)

1. `healthz` v2 backend fields and the 12 REST operations still exist
2. Alembic `upgrade head` twice = no-op, `downgrade base` removes all six tables, `upgrade head` rebuilds
3. Backfill report: counts + independently recomputed row digests match, second run inserts 0 rows
4. Typed columns (`bigint`, `timestamptz`, `date`) and row-level fidelity (including half-cent leases)
5. Full row parity for members/leases/invoices/audit/outbox/counters between SQLite and PostgreSQL
6. SQLite→dual write keeps both databases identical
7. Rollback: dual-written rows readable via API and the untouched v1 `SqliteStore`; SQLite integrity intact
8. End-to-end REST flow, status codes, error detail codes and parity across read backends
9. `Decimal ROUND_HALF_UP` pricing on both backends (gold 3-day = 330/17/313, platinum 6-day = 660/83/577)
10. 8 concurrent pays → one transition, one audit, one outbox, one counter increment
11. 4 concurrent invoice issues → one row, one audit, one outbox, one 201 + three 200
12. audit/outbox/counters identical after dual writes
13. Partial unique indexes and CHECK constraints reject bad rows with SQLSTATE 23505/23514
14. Full `postgres/postgres` cutover: writes reach only PostgreSQL, SQLite frozen, PG-native concurrency holds

See `evidence/` for the real runs behind these claims, `REVIEW.md` for the AC-by-AC delivery audit, and `HANDOFF.md` for next steps.
