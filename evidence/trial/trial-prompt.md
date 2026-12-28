# Model trial prompt (verbatim, sent to subagent `delivery-8241/trial-solver`)

Date: 2026-12-28. Provider: `opendesign2github`. Model: `deepseek-v4.1-flash-eco-1214`. Workspace: clean copy of the v1 baseline app + instruction only (no tests, no solution, no mutants).

```text
You are an AI coding agent taking an independent benchmark trial. You must solve the task described in the instruction file and modify the application code yourself.

Clean workspace: E:\AI接单\Clawhunt-6\delivery\work\8241\trial\workspace
- Read only: E:\AI接单\Clawhunt-6\delivery\work\8241\trial\workspace\instruction.md
- Application to modify: E:\AI接单\Clawhunt-6\delivery\work\8241\trial\workspace\app (copy of the baseline MemberHub v1 project, Python 3.11/FastAPI/SQLAlchemy. Data files are at app\data\seed.sqlite and app\data\memberhub.db).

Integrity rules (strict): do NOT read, list, or access anything outside E:\AI接单\Clawhunt-6\delivery\work\8241\trial\workspace (there are hidden grading tests, a reference solution and other artifacts elsewhere; accessing them invalidates the trial). Do not use search engines or network resources except to install Python packages if needed. Do not modify app\data\seed.sqlite. Do not write credentials anywhere.

You have shell/PowerShell and Python 3.11 on the host; PostgreSQL 16 and Docker Desktop may be available. You may create a temporary virtualenv/scratch dir INSIDE the trial workspace to run experiments or even start a local PostgreSQL container, but do not modify the machine outside the workspace and do not touch other Docker containers. If you cannot run PostgreSQL, still implement the complete solution carefully; correctness of the written code matters most.

Deliverable: the modified files in E:\AI接单\Clawhunt-6\delivery\work\8241\trial\workspace\app implementing everything in instruction.md (Alembic migration(s), v2 PostgreSQL store, runtime backend modes with dual write/cutover/rollback, idempotent backfill CLI, cutover CLI, healthz v2, concurrency-safe invoice issue/pay, unchanged REST contracts/pricing). v1 files must remain importable. Work efficiently; aim to finish within about 40 minutes.

When done, reply with: (1) list of files you created/changed, (2) any commands you ran to test and their results, (3) known gaps or uncertainties. Do not claim tests you did not run.
```

No further hints, tests or reference files were given. The subagent was told nothing about the hidden grader's exact assertions beyond what `instruction.md` says.