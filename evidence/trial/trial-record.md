# Model trial record

## Identity and setup

| Field | Value |
|---|---|
| Model | `deepseek-v4.1-flash-eco-1214` (provider `opendesign2github`, explicit model selection) |
| Trial agent | subagent `delivery-8241/trial-solver` (independent context, separate conversation) |
| Date | 2026-12-28 (Asia/Shanghai) |
| Start / finish | about 17:27 -> 17:56 CST (~28 min wall clock; job started ~09:27Z, completion message received ~09:56Z) |
| Prompt | `evidence/trial/trial-prompt.md` (verbatim) |
| Workspace given | `trial/workspace/`: `instruction.md` + copy of `task/environment/app` only. No tests, no solution, no mutants, no evidence |
| Tools available | host shell/PowerShell, Python 3.11.9, Docker Desktop (own disposable `postgres:16` container on 127.0.0.1:55432, project dir `trial/workspace/scratch`, deleted afterwards) |
| Token usage | **not exposed** by the subagent interface (no usage/token field was returned); wall-clock time is recorded above and in `evidence/timing-tokens.md`. Tool-wait durations were not instrumented per call. |

## What the trial model delivered

- Modified: `memberhub/config.py` (PG/state/source/report env + URL normalisation), `memberhub/main.py` (v2 runtime, per-request backend resolution, healthz v2, keeps `app.state.store` as a SqliteStore subclass).
- Added (12 files): `alembic.ini`; `migrations/{env.py,script.py.mako,versions/__init__.py,versions/0001_v2_schema.py}`; `memberhub/{v2_models.py,v2_store.py,sqlite_v2.py,dual.py,runtime.py}`; `memberhub/ops/{__init__.py,backfill.py,cutover.py}`.
- Unchanged: `service.py`, `pricing.py`, `v1_models.py`, `v1_store.py`, `clock.py`, both data files, `scripts/*` (seed hash verified identical before and after).
- Full unified diff against the baseline: `evidence/trial/trial-solution.diff` (1,942 lines). The implementation is structurally different from the reference solution (own runtime/dual/sqlite wrappers), so it is an independent solution, not a copy.

## Commands the trial model reported running (its own self-tests)

- `alembic -c alembic.ini upgrade head` twice (second is a no-op), `downgrade base` (leaves only empty `alembic_version`), `upgrade head` again; verified 3 unique/partial indexes, 5 plain indexes, 14 CHECKs, 3 FKs, typed columns against `pg_indexes`/`pg_constraint`.
- `python -m memberhub.ops.backfill`: first run inserted 2500/1500/1000/5000/5000/5 rows, exit 0; second run all `inserted_this_run=0`, exit 0, identical counts+sha256; an independent digest recomputation matched all 6 tables; mismatch exit 1 verified by inserting an extra PG row.
- Scratch HTTP tests (deleted): three runtime modes healthz; sqlite/sqlite -> sqlite/dual -> postgres/dual writes; rollback to sqlite/sqlite readable via API and untouched v1 `SqliteStore`; postgres/postgres writes only PG; uvicorn+httpx 10 concurrent invoice issues on the same lease/period -> `[200 x9, 201 x1]`, one invoice row, one `issue` audit, one `invoice.issued` outbox; 10 concurrent pays -> all 200, one `paid_at`, one `pay` audit/outbox; invalid states/URL-missing/cutover-arg errors.
- `python -m compileall -q memberhub migrations` and full import check passed.
- Trial's own caveats: not run inside the official task compose/Harbor entrypoint (only a standalone PostgreSQL 16 container + direct URL); dual-write is not 2PC (both flush, then commit; a crash between commits could split); cross-process dual serialisation relies on SQLite `BEGIN IMMEDIATE`; healthz checks connection/tables rather than the Alembic head revision.

## Independent grading result (hidden 14-check suite)

The final snapshot `trial/submission/app` (copied after the trial finished, before grading) was graded with the same harness as the reference:

```
python tools\run_scenario.py --name trial --mode app --app-dir trial/submission/app --skip-build
verifier_exit=0 reward=1
14 passed in 125.96s (0:02:05)
REWARD=1
```

- Log: `evidence/logs/trial.log`; pytest detail: `evidence/verifier-logs/trial/pytest.log`; reward 1.
- Backfill report from the graded run: `status=ok`; member digest `3c494be6ef428b64...`, audit digest `9300967906f981f0...` — identical to the reference runs (`evidence/reproducibility.md`).
- **Result: the trial model solved the task end-to-end from `instruction.md` + baseline only and passed all 14 hidden checks on the first graded run.** One strong-model trial, one pass. This is an upper-bound datapoint: the trial model is the same family as the author model, ran with host Docker and a generous 40-minute budget; no lightweight-model trial was possible in this environment (only provider `opendesign2github` with this one model is configured for subagents).
