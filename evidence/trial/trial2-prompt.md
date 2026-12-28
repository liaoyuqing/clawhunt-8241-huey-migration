# Model trial prompt — ATTEMPT 2 (strengthened version, verbatim)

Date: 2026-12-28 (Asia/Shanghai). Provider: `opendesign2github`. Model: `deepseek-v4.1-flash-eco-1214`. Workspace: clean copy of the real Huey 3.0.3 baseline app + the strengthened instruction only (no tests, no solution, no mutants). Attempt 2 after task strengthening (prepare / live-safe backfill).

```text
You are an AI coding agent taking an independent benchmark trial. Solve the task described in the instruction file by modifying the application code yourself.

Clean workspace: E:\AI接单\Clawhunt-6\delivery\work\8241\trial\workspace
- Read only: E:\AI接单\Clawhunt-6\delivery\work\8241\trial\workspace2\instruction.md
- Application to modify: E:\AI接单\Clawhunt-6\delivery\work\8241\trial\workspace2\app (a copy of the real Huey 3.0.3 source tree; data\seed_huey.sqlite is the legacy SQLite queue).

Integrity rules (strict): do NOT read, list, or access anything outside E:\AI接单\Clawhunt-6\delivery\work\8241\trial\workspace (hidden grading tests, a reference solution and other artifacts exist elsewhere; accessing them invalidates the trial). Do not use web search/browse GitHub or upstream Huey source: implement from the instruction and the baseline code in front of you. You may pip-install packages and run local experiments. Do not modify app\data\seed_huey.sqlite. Do not write credentials anywhere.

You have shell/PowerShell, Python 3.11 and Docker Desktop on the host. You may start your OWN disposable PostgreSQL container for testing inside the trial workspace's scratch dir (e.g. docker run --name huey-trial-pg2 -p 127.0.0.1:55434:5432 postgres:16), but do not touch other containers, databases or files outside the workspace. If Docker is unavailable, still write the complete solution carefully.

Deliverable: modified/added files in E:\AI接单\Clawhunt-6\delivery\work\8241\trial\workspace2\app implementing all of instruction.md: huey/storage.py PostgresStorage (Postgres schema/table_prefix, full BaseStorage semantics, LISTEN/NOTIFY blocking dequeue, FOR UPDATE SKIP LOCKED, fork-safe), huey/api.py PostgresHuey + export, huey/migration.py (live MigratingStorage/open_storage honoring atomic state file with allowed pairs sqlite/sqlite -> sqlite/dual -> postgres/dual -> postgres/postgres, dual writes with parity, backfill CLI with sequence advancement + report digests, cutover/status CLI). Existing Huey backends must keep working. Work efficiently; aim to finish within about 50 minutes. Pay special attention to the zero-downtime order in the instruction (prepare -> dual-write -> backfill with live rows present -> cutover) and the backfill report/digest semantics for live targets.

When done, reply with: (1) list of files created/changed, (2) commands you ran to test and their real results (including any PostgreSQL container you used), (3) known gaps or uncertainties. Do not claim tests you did not run.
```

No hints about specific hidden assertions beyond `instruction.md` were given.