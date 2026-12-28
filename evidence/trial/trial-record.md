# Model trial record — ATTEMPT 1 (original 24-check version, before strengthening)

## Setup

| Field | Value |
|---|---|
| Model | `deepseek-v4.1-flash-eco-1214` (provider `opendesign2github`) |
| Trial agent | `delivery-8241/trial-huey-solver` (independent subagent) |
| Date | 2026-12-28, launched ~22:43 CST, finished ~23:33 CST (~50 min wall clock) |
| Prompt | `evidence/trial/trial-prompt.md` (verbatim) |
| Workspace | clean copy `trial/workspace`: `instruction.md` + Huey 3.0.3 baseline app + seed only; no hidden tests, no solution, no mutants; no web/GitHub lookup allowed |
| Tools | host shell, Python 3.11, own disposable `huey-trial-pg` postgres:16 container on 127.0.0.1:55433 |
| Token usage | not exposed by the subagent interface; wall clock recorded instead |

## What the trial model delivered

- Modified `huey/__init__.py`, `huey/api.py`, `huey/storage.py`; added `huey/migration.py` (own implementation: own Postgres DDL/connection handling, LISTEN/NOTIFY blocking dequeue, `FOR UPDATE SKIP LOCKED`, `peek_many`, autocommit single-statement round trips, fork-safe resets; own state/dual/backfill/cutover layer with id/sequence alignment and legacy BLOB-key normalisation).
- Snapshot: `trial/submission/app`; unified diff against baseline: `evidence/trial/trial-solution.diff` (1,557 diff lines; 3 files changed, 1 added). Seed file hash unchanged: `60ccd125…`.
- Its self-tests (from its own report; scripts under its scratch dir, later removed): PG smoke incl. blocking wake 0.00 s / timeout 2.02 s; backfill first run exit 0 inserting task480/schedule120/kv200/counter4 and second run exit 0 with all `inserted_this_run=0` and unchanged digests; independent digest recomputation; sequence advance 480/120 → new ids 481/121; mismatch exit 1 when target has extra rows (old spec); cutover/status CLI incl. invalid pairs and missing-DSN exit 2; dual parity and rollback; 8-thread×600 and 4-process×400 exact-once; 4-thread schedule; 6-worker Consumer executing 240 real Huey tasks in 6 s; enqueue 2000 = 10.34 s; backfill 4000+800+1200 = 1.88 s; dequeue 6000 = 30.14 s (exceeded the then-25 s budget; budget was raised to 60 s for host-load tolerance before grading); upstream pytest on Windows hit a pre-existing `ktserver` collection issue.

## Grading result (original 24-check suite, original test_14 assertion)

```
python tools\run_scenario.py --name trial --mode app --app-dir trial/submission/app --skip-build
verifier_exit=1 reward=0
23 passed, 1 failed in 121.45s
REWARD=0
```

- PASSED: 23 of 24 checks (01–13, 15–24) — including all Postgres storage semantics, backfill/sequence/idempotency, dual parity both directions, rollback, real Huey task/result roundtrips, postgres-only freeze and 6-thread parallel Huey execution, bulk perf (now under 60 s budget), prefix/queue isolation.
- FAILED: `test_14_cutover_state` only, at `assert printed["state"] == {...}` → `KeyError: 'state'`. The trial's `cutover` prints the state fields at the top level (`{"read_backend":...,"write_backend":...}`), which satisfies the instruction wording ("prints a JSON line containing the state"); the hidden test over-specified a `state` wrapper key. This was a **test defect, not a functional gap**.
- Logs: `evidence/logs/trial.log`, `evidence/verifier-logs/trial/pytest.log`, `evidence/verifier-logs/trial/reward.txt` (kept unchanged as the historical attempt-1 record).

## Relaxation of test_14 and consequence

- With lead approval, `test_14` now accepts either form: `printed.get("state", printed) == expected`. Baseline still fails (module import errors) and the mutant `m10_cutover_no_pair_validation` is still killed by this test (invalid pairs accepted → exit 0 instead of 2).
- After this relaxation, attempt 1's implementation would pass all 24 checks → it effectively solved the original version on the first attempt. Per lead's instruction ("若唯一模型仍首试通过，要继续加强任务本身而不是改写记录"), the task itself was strengthened: added zero-downtime `prepare` (sequence pre-seeding), live-target-safe backfill verification (`matched_source_count`, `extra_target_count`, projection digest, dual baseline reconciliation for legacy rows touched during dual), rewritten `test_13` (prepare → dual live writes → backfill superset → target-only extra row → tamper mismatch) and `test_23` (concurrent dual writes + backfill), added fresh read-path assertions to `test_20` (kills the previously surviving mutant m9).
- Attempt 2 (same model, fresh clean workspace, updated instruction) is recorded separately in `evidence/trial/trial2-record.md`; this file is kept as the honest attempt-1 history.
