# Milestones, dependency graph and checkpoints — Huey 3.0.3 → PostgreSQL 16 upgrade + online migration

Source project: **Huey** (https://github.com/coleifer/huey, MIT, Charles Leifer). Baseline tag **3.0.3** (short `98fac4e`); the first-class PostgreSQL capability is present in upstream **3.2.0** (short `f5af517`): `PostgresStorage` / `PostgresHuey` with LISTEN/NOTIFY blocking dequeue and `FOR UPDATE SKIP LOCKED`. The online SQLite→PostgreSQL migration layer (`huey.migration`) is the task-specific engineering surface on top of that real evolution.

```mermaid
graph LR
  M0[M0 Real baseline + seed] --> M1[M1 PostgreSQL storage backend]
  M1 --> M2[M2 Migration core: kv/counter/backfill]
  M2 --> M3[M3 Zero-downtime prepare + live-safe backfill]
  M3 --> M4[M4 Dual-write/cutover/rollback + live Huey concurrency]
  M4 --> M5[M5 Harbor packaging + 24 hidden checks + reference]
  M5 --> M6[M6 12 mutants + 2 model trials + anti-cheat/provenance]
  M1 -. parallel authoring .- M2
```

`deps.json` holds the machine-readable adjacency list (7 nodes, 6 edges, `parallel_groups: {P1: [M1, M2]}`).

| Id | Deliverable | Depends on | Checkpoint (from repo root) | Exit criterion |
|---|---|---|---|---|
| M0 | Huey 3.0.3 tree (MIT LICENSE kept), `data/seed_huey.sqlite` written through real `SqliteStorage` methods (seed 20261228; 480/120/200/4 rows; sha256 `60ccd125…`) | — | `python tools/checkpoint.py M0` | version 3.0.3, LICENSE, no PostgresStorage in baseline, seed sha256+counts, generator present |
| M1 | `huey/storage.py` `PostgresStorage` (typed PG schema/prefix, per-queue isolation, full BaseStorage contract, 8-thread/4-process exact-once, blocking NOTIFY, atomic schedule), `huey/api.py`/`__init__.py` `PostgresHuey` | M0 | `python tools/checkpoint.py M1` | fresh scenario: tests 01(+existing backends),02,03,06 PASSED; `class PostgresStorage` present in workspace |
| M2 | `huey/migration.py` state/default sqlite selection, digest/canonicalisation, kv/counter/`put_if_empty` semantics, idempotent verified backfill with `ON CONFLICT` + `setval` sequence advancement | M1 | `python tools/checkpoint.py M2` | fresh scenario: tests 04,05,10,11,12 PASSED |
| M3 | `prepare` CLI (tables + task/schedule sequence pre-seed), live-safe backfill accepting target superset with `matched_source_count`/`extra_target_count` and projection digest, dual baseline reconciliation for legacy rows, concurrent dual-write + backfill test | M2 | `python tools/checkpoint.py M3` | fresh scenario: tests 13,23 PASSED |
| M4 | Live `MigratingStorage`/`open_storage`, state machine `sqlite/sqlite → sqlite/dual → postgres/dual → postgres/postgres`, dual parity both read directions, rollback integrity, real Huey task/result flow across cutover, postgres-only freeze + fresh read paths, exact-once threads/processes | M3 | `python tools/checkpoint.py M4` | fresh scenario: tests 07,08,09,14–21 PASSED |
| M5 | `task.toml`, `instruction.md`, `environment/` (Dockerfile+compose+baseline+seed), `solution/solve.sh`+ref, `tests/` 24 checks + `test.sh` | M4 | `python tools/checkpoint.py M5` (two scenarios) | empty submission: collection errors, reward 0; reference: 24 passed, reward 1 |
| M6 | `mutants/` 12 definitions + diffs, mutation report, independent model trials (attempt 1 old spec: 23/24; attempt 2 strengthened spec), anti-cheat audit, `sources.csv`/licenses | M5 | `python tools/checkpoint.py M6` | 12/12 mutants killed; trial records/prompts, anti-cheat, mutation report present; secret scan 0 |

## Parallelism and checkpoint semantics

- M1 (PostgreSQL backend) and M2 (migration core) can be developed in parallel after M0; backfill/cutover execution depends on both.
- `tools/checkpoint.py` is host Python (stdlib only); M1–M5 run real scenarios with `tools/run_scenario.py` and assert on fresh verifier logs; M0/M6 are offline checks.
- Checkpoints reuse the local image `huey-8241-mig:local`, first built by `python tools/run_scenario.py --name reference --mode reference`.
- Measured wall-clock and token-accounting limits are in `evidence/timing-tokens.md`; checkpoint outputs in `evidence/checkpoint-M0…M6.log`.
