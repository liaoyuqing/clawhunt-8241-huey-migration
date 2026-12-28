# Model trial record — ATTEMPT 2 (strengthened version: prepare + live-safe online backfill)

## Setup

| Field | Value |
|---|---|
| Model | `deepseek-v4.1-flash-eco-1214` (provider `opendesign2github`) — same model as attempt 1 |
| Trial agent | `delivery-8241/trial-huey-solver-2` (fresh independent subagent, fresh clean workspace) |
| Date | 2026-12-28, launched ~23:43 CST; workspace files last modified ~23:57 CST; the authoring session was interrupted around 00:22 CST before the subagent's closing message arrived (the agent is now inactive). The submitted workspace snapshot was graded unchanged. |
| Prompt | `evidence/trial/trial2-prompt.md` (verbatim) |
| Workspace | `trial/workspace2`: `instruction.md` (strengthened version with `prepare`, zero-downtime order, live-superset backfill report/projection digest) + Huey 3.0.3 baseline + seed only; no hidden tests, no solution, no mutants; no web/GitHub lookup allowed |
| Tools | host shell, Python 3.11, Docker Desktop (own `huey-trial-pg2` container planned on 127.0.0.1:55434) |
| Token usage | not exposed by the subagent interface; wall clock recorded instead |

## What the trial model delivered

- Modified `huey/__init__.py`, `huey/api.py`, `huey/storage.py`; added `huey/migration.py` (own implementation with its own DDL/connection handling, `_dual_incr`/dual parity checks, backfill/prepare/cutover CLI).
- Snapshot: `trial/submission2/app`; unified diff against baseline: `evidence/trial/trial2-solution.diff` (1,892 diff lines; 3 files changed, 1 added). Seed file hash unchanged: `60ccd125…`. No reference or hidden-test files were accessible in its workspace.

## Grading result (strengthened 24-check suite)

```
python tools\run_scenario.py --name trial2 --mode app --app-dir trial/submission2/app --skip-build
verifier_exit=1 reward=0
23 passed, 1 failed in 146.65s
REWARD=0
```

- PASSED: 23 of 24 — all PostgreSQL backend checks, backfill report/sequences/idempotency, cutover state machine (with the relaxed top-level-or-wrapped state output), dual parity when stores are pre-seeded (empty-start tests 15/16/17/18/19), rollback, real Huey tasks/results, postgres-only freeze + fresh read paths, exact-once concurrency and bulk perf.
- FAILED: `test_13_backfill_mismatch` at `storage.incr(b"task-rate", 1) == 38` after `prepare` + `cutover sqlite/dual` on the legacy seed: its dual-write layer raised `ConfigurationError: huey migration parity error: incr returned 38 (SQLite) vs 1 (PostgreSQL) for key 'task-rate'`. This is a **genuine engineering gap** in the strengthened requirement, not a test-format issue: the seed's legacy counter rows (and legacy kv rows) exist in SQLite before the historical backfill; the first dual write that touches them (increment / put_if_empty / pop / dequeue of legacy rows) must reconcile the PostgreSQL baseline first, otherwise the two stores diverge. Our reference implementation solves this via on-demand baseline synchronisation (`_sync_baseline` in MigratingStorage).
- Logs: `evidence/logs/trial2.log`, `evidence/verifier-logs/trial2/pytest.log`, `evidence/verifier-logs/trial2/reward.txt`.

## Difficulty summary (both attempts, honest record)

| Attempt | Task version | Model result on the 24-check suite | Interpretation |
|---|---|---|---|
| 1 | original (24 checks, no prepare/live-superset semantics) | 23/24 passed under the original test_14; only failure was an over-specified CLI wrapper assertion (test defect) → after accepting top-level state it is a full solve | first-try full solution → per lead rule, strengthened the task itself |
| 2 | strengthened (prepare sequence pre-seeding + live-target backfill superset/projection + dual baseline reconciliation for legacy rows + concurrent dual-write/backfill test + fresh postgres-only read-path assertions) | 23/24 passed, reward 0; failed test_13 on genuine cross-store incr parity with legacy rows | the strengthened requirement is not first-try trivial even for the same strong model; no further strengthening was done after this attempt |

- Attempt 1's 23/24 result and the test_14 relaxation reason are kept unchanged in `evidence/trial/trial-record.md` and the original logs (`evidence/verifier-logs/trial/`, `evidence/logs/trial.log`).
- This trial was run once per version; no hints about hidden assertions beyond `instruction.md` were given. Token counts and per-tool timings were not exposed by the subagent interface.
