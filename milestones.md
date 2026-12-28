# Milestones, dependency graph and checkpoints

Task: MemberHub v1 (SQLite) → v2 (PostgreSQL 16) migration with dual-write cutover, rollback, verified idempotent backfill and a Harbor grading suite.

```mermaid
graph LR
  M0[M0 Baseline + seed] --> M1[M1 Alembic v2 schema]
  M0 --> M2[M2 Idempotent backfill CLI]
  M1 --> M3[M3 Dual write / cutover / rollback / concurrency]
  M2 --> M3
  M3 --> M4[M4 Harbor packaging + 14-test grader + reference solution]
  M4 --> M5[M5 Mutants + model trial + anti-cheat + sources]
  M1 -. parallel authoring .- M2
```

The machine-readable adjacency list is `deps.json` (nodes, edges, `parallel_groups`, critical path).

| Id | Deliverable | Depends on | Parallel | Checkpoint command (from repo root) | Exit criterion |
|---|---|---|---|---|---|
| M0 | v1 code, deterministic seed (seed=20261228, 2500/1500/1000/5000/5000 rows), Alembic/pg driver pinned in image | — | P0 | `python tools/checkpoint.py M0` | seed SHA-256, row counts and special half-cent lease ids match |
| M1 | `alembic.ini`, `migrations/` (revision `0001_v2_schema`), `memberhub/v2_models.py`, `pg_store.py` | M0 | P1 (with M2) | `python tools/checkpoint.py M1` | fresh reference scenario: `test_01` + `test_02` PASSED (upgrade twice, downgrade base removes all 6 tables, upgrade head) |
| M2 | `memberhub/ops/backfill.py`, `ops/common.py` (canonical digest) | M0 (execution also needs M1 schema) | P1 | `python tools/checkpoint.py M2` | fresh scenario: `test_03/04/05` PASSED; `backfill_report.json` status ok with count+digest equality; second run inserts 0 rows |
| M3 | `memberhub/stores.py` (mode state, DualStore, StoreManager), `ops/cutover.py`, v2 `main.py`, locking `v1_store.py` | M1, M2 | P2 | `python tools/checkpoint.py M3` | fresh scenario: `test_06..12` + `test_14` PASSED; state file ends at `postgres/postgres`; rollback reads through API and v1 store; concurrency invariants hold |
| M4 | `task.toml`, `instruction.md`, `environment/` (Dockerfile + compose + baseline app), `solution/solve.sh`, `tests/` 14 pytest checks, `tests/test.sh` | M3 | P3 | `python tools/checkpoint.py M4` (runs two clean scenarios) | empty submission = 14 errors (reward 0); reference solution = 14 passed (reward 1) |
| M5 | `mutants/` 8 transforms + diffs, `evidence/mutation-results.json` + report, `evidence/trial/`, `evidence/anti-cheat.md`, `sources.csv`, `sources-and-licenses.md` | M4 | P4 | `python tools/checkpoint.py M5` | 8/8 mutants killed; trial record + prompt present; anti-cheat audit present; secret-pattern scan on the repo = 0 hits |

## Parallelism notes

- M1 (schema/migration) and M2 (backfill code) can be written in parallel after M0; a backfill can only run once M1's migration exists.
- Within M4, the environment image, instruction, and tests can be authored in parallel, but the graded run needs all three.
- M5's mutation campaign reuses the M4 harness (`tools/run_scenario.py`): each mutant gets a fresh copy of the reference-solved workspace and a fresh PostgreSQL volume, so results do not contaminate each other.

## Checkpoint semantics

- `tools/checkpoint.py` is host Python (standard library only) and drives Docker via `tools/run_scenario.py`.
- M1–M4 run real scenarios and assert on fresh verifier logs / recorded state, not on prose.
- Evidence logs land in `evidence/logs/<scenario>.log` and `evidence/verifier-logs/<scenario>/`. Checkpoint M4 takes the longest (two scenarios: baseline + reference).
- The exact measured wall-clock times and token-accounting limits are recorded in `evidence/timing-tokens.md`.
