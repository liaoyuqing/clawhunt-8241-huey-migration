# Reproducibility — Huey 3.0.3 -> PostgreSQL upgrade task

Generated 2026-12-28 from the real verifier logs under evidence/verifier-logs/.

## Seed and provenance

- task/environment/app/data/seed_huey.sqlite sha256 `60ccd125c959506710bb2d1bcdaada90b1d1b824a96d07892c02911fd29d2f81`; generated twice with task/environment/seed/gen_seed.py, identical sha256 both times.
- Baseline huey/__init__.py reports 3.0.3; LICENSE (MIT, Charles Leifer) present; git ls-remote output for tags 3.0.3 / 3.2.0 in evidence/upstream-provenance.txt.

## Verifier runs

| scenario | passed checks | failed checks | summary |
|---|---|---|---|
| baseline | 0 | 0 | 15 errors in 3.46s |
| ref4 | 24 | 0 | 24 passed in 115.03s (0:01:55) |
| ref6 | 24 | 0 | 24 passed in 157.35s (0:02:37) |
| ref10 | 24 | 0 | 24 passed in 180.40s (0:03:00) |
| ref11 | 24 | 0 | 24 passed in 236.28s (0:03:56) |
| trial | 23 | 1 | 1 failed, 23 passed in 121.45s (0:02:01) |
| trial2 | 23 | 1 | 1 failed, 23 passed in 146.65s (0:02:26) |
| cp-M1 | 24 | 0 | 24 passed in 186.82s (0:03:06) |
| cp-M2 | 24 | 0 | 24 passed in 155.48s (0:02:35) |
| cp-M3 | 24 | 0 | 24 passed in 83.54s (0:01:23) |
| cp-M4 | 24 | 0 | 24 passed in 72.86s (0:01:12) |
| cp-M5-empty | 0 | 0 | 15 errors in 1.54s |
| cp-M5-ref | 24 | 0 | 24 passed in 117.91s (0:01:57) |

Reference runs on the final/previous strengthened versions ref4, ref6, ref10, ref11 each passed all 24 checks with identical test-id sets: **False**

## Notes

- Every scenario runs in a fresh PostgreSQL 16 volume (`docker compose down -v`) with a fresh copy of the Huey 3.0.3 workspace (except trial, which uses its graded snapshot).
- Test wall-time varies with host load (trial subagents and Docker builds ran concurrently): reference runs observed 115-181 s. All 24 checks pass in each clean reference run with load-tolerant performance budgets (60 s each).
- The untouched baseline fails at pytest collection (15 import errors across test modules that import the missing huey.migration / PostgresHuey); reward 0.
- Attempt 1 trial (old spec) 23/24, attempt 2 trial (strengthened spec) 23/24; see evidence/trial/trial-record.md and trial2-record.md.
