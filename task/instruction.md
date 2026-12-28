# MemberHub v1 → v2: PostgreSQL migration with dual-write cutover

## Context

`/app` contains **MemberHub**, a small commercial-membership back office written in Python 3.11 with FastAPI and SQLAlchemy 2. Its data lives in one SQLite file. Four domains depend on each other:

- `members`: tier (`silver`/`gold`/`platinum`) and status state machine (`active`/`suspended`/`closed`), soft delete;
- `leases`: belong to a member, overlap check, per-day rate fixed at creation from the member's tier;
- `invoices`: belong to a lease and member; amount = `daily_rate_cents × unit_count × inclusive_days`, minus a tier discount (0%, 5%, 12.5%) computed with `Decimal` and `ROUND_HALF_UP`; due date is the lease `billing_day` in the month after issue;
- `audit_events` + `outbox_events`: every mutating command appends one audit row and one outbox row with sequential IDs (`A-0000001`, `O-0000001`); `counters` allocate IDs (`M-`, `L-`, `I-`, `INV-`).

`data/seed.sqlite` and `data/memberhub.db` contain the same deterministic synthetic dataset (seed `20261228`): 2500 members, 1500 leases, 1000 invoices, 5000 audit events, 5000 outbox events, 5 counters. Names and money are fictional. `service.py` and `pricing.py` hold the business rules and must stay the single source of truth for both databases. A legacy one-shot script `scripts/migrate_v1_to_v2.py` is kept for history only; it is not idempotent and is not the v2 backfill.

The REST surface is frozen: 12 operations (11 business endpoints plus `GET /healthz`) on `memberhub.main:app`, with the status codes, JSON field names and error `detail` codes of v1. A hidden pytest suite grades the result.

## What you must deliver

Upgrade the application so PostgreSQL 16 is the target database and the switch from SQLite is safe, reversible while dual-writing, and verified row by row.

### 1. PostgreSQL schema through Alembic

- `alembic.ini` in `/app`; migrations under `/app/migrations`; `env.py` reads `MEMBERHUB_PG_URL` (fallback `sqlalchemy.url`). Single revision, head id `0001_v2_schema`.
- `alembic -c alembic.ini upgrade head` must succeed, and repeated invocation must be a no-op. `alembic -c alembic.ini downgrade base` must remove all six tables (`members`, `leases`, `invoices`, `audit_events`, `outbox_events`, `counters`), leaving only Alembic's version table empty; upgrading again recreates everything.
- Tables and typed columns (names are exact):
  - `members(id text pk, name text not null, tier text not null, status text not null, seat_limit integer not null, created_at timestamptz not null, updated_at timestamptz not null, deleted_at timestamptz null)`
  - `leases(id text pk, member_id text not null → members.id, unit_count integer not null, start_date date not null, end_date date not null, billing_day integer not null, daily_rate_cents integer not null, status text not null, created_at timestamptz not null, updated_at timestamptz not null)`
  - `invoices(id text pk, invoice_no text not null, lease_id text not null → leases.id, member_id text not null → members.id, period_start date not null, period_end date not null, days integer not null, subtotal_cents bigint not null, discount_cents bigint not null, amount_cents bigint not null, status text not null, issued_at timestamptz not null, due_date date not null, paid_at timestamptz null, created_at timestamptz not null, updated_at timestamptz not null, deleted_at timestamptz null)`
  - `audit_events(id text pk, entity_type text not null, entity_id text not null, action text not null, actor text not null, payload text not null, created_at timestamptz not null)`
  - `outbox_events(id text pk, dedupe_key text not null, topic text not null, aggregate_type text not null, aggregate_id text not null, payload text not null, created_at timestamptz not null, published_at timestamptz null)`
  - `counters(name text pk, value integer not null)`
- Indexes and constraints:
  - unique partial index `uq_invoices_live_period` on `(lease_id, period_start, period_end)` `WHERE deleted_at IS NULL`;
  - unique partial index `uq_invoices_number_live` on `(invoice_no)` `WHERE deleted_at IS NULL`;
  - unique index `uq_outbox_dedupe` on `(dedupe_key)`;
  - non-unique indexes `ix_leases_member(member_id)`, `ix_invoices_lease(lease_id)`, `ix_invoices_member(member_id)`, `ix_audit_entity(entity_type, entity_id)`, `ix_outbox_aggregate(aggregate_type, aggregate_id)`;
  - CHECK constraints mirroring v1: member tier/status values and `seat_limit` 1..500; lease status values, `unit_count` 1..100, `billing_day` 1..28, `daily_rate_cents >= 0`, `end_date >= start_date`; invoice status values, all three cents columns `>= 0`, `days >= 1`, `period_end >= period_start`. Use the v1 constraint names (`ck_members_tier`, `ck_leases_units`, `ck_invoices_amount`, …).
- Timestamps are stored in UTC with second precision and rendered as `YYYY-MM-DDTHH:MM:SSZ`; dates as `YYYY-MM-DD`; money stays integer cents (SQLite integers ↔ PG `integer`/`bigint`).

### 2. Runtime backend modes

- State file JSON: `{"read_backend": "…", "write_backend": "…"}` at `$MEMBERHUB_STATE_FILE` (default `<app>/data/backends.json`). No file means `sqlite/sqlite`. Read it on **every request** so switches apply without restart; write it atomically.
- Allowed pairs, only these: `sqlite/sqlite`, `sqlite/dual`, `postgres/dual`, `postgres/postgres`. Any other pair is invalid.
- `read_backend` selects the store for GET endpoints; `write_backend` selects the store for mutating endpoints: `sqlite`, `postgres`, or `dual` (run the same command against both stores in one critical section, producing identical IDs, audit rows, outbox rows and counter values in both).
- `postgres/dual` is the normal production state after cutover; rollback to `sqlite/sqlite` (or `sqlite/dual`) must make everything written during dual-write visible through the API and through the untouched v1 `SqliteStore`. Cutover and downgrade must never modify or delete SQLite data.
- In `postgres/postgres`, writes reach only PostgreSQL and SQLite stops receiving new rows. A rollback is not expected after that state.
- A mode needing PostgreSQL fails cleanly if `MEMBERHUB_PG_URL` is unset.
- `GET /healthz` in v2 returns `200` with `{"status":"ok","service":"memberhub","schema_version":"v2","read_backend":"…","write_backend":"…"}`; when the read backend is unavailable return `503` with `{"status":"error",…}`. All other endpoints keep v1 paths, methods, status codes, payload fields and error `detail` strings (e.g. `member_closed`, `lease_overlap`, `lease_has_invoices`, `period_out_of_lease`, `member_has_active_leases`, `invalid_tier`).

### 3. Backfill CLI (idempotent and verified)

`python -m memberhub.ops.backfill [--source PATH] [--target URL] [--report PATH]`

- Defaults: source `$MEMBERHUB_SOURCE_DB` or `<app>/data/memberhub.db`; target `$MEMBERHUB_PG_URL`; report `$MEMBERHUB_BACKFILL_REPORT` or `<app>/data/backfill_report.json`. Requires the schema at head.
- Copies all rows of the six tables preserving IDs and values, converting only the storage types described above; already-present rows are left untouched (insert on conflict do nothing). `counters.value` becomes `GREATEST(existing, source)`. It must be safe to run twice: second run prints success, changes nothing, inserts 0 rows, and produces identical counts and digests.
- After copying, compare source and target per table (count and row digest) and write a JSON report:
  `{"status":"ok"|"mismatch","source":"…","target":"… (password redacted)","tables":{"members":{"source_count":int,"target_count":int,"source_sha256":hex,"target_sha256":hex,"inserted_this_run":int,"ok":bool}, … all six tables including counters …}}`
- Digest definition (tests recompute it independently): for each table take the columns in the order listed in section 1; one row → JSON object with `sort_keys=True`, separators `(",",":")`, `ensure_ascii=False`; timestamps as `YYYY-MM-DDTHH:MM:SSZ` UTC, dates `YYYY-MM-DD`, integers as JSON numbers, null as `null`, strings verbatim (`payload` unchanged); sort rows by `id` (counters by `name`); join lines with `\n` and add a trailing `\n` when non-empty; SHA-256 of the UTF-8 bytes (empty table → SHA-256 of empty bytes).
- Exit codes: `0` all tables match, `1` mismatch (report still written), `2` usage/config/database error. Print a short JSON summary to stdout.

### 4. Cutover CLI

`python -m memberhub.ops.cutover --read {sqlite,postgres} --write {sqlite,dual,postgres} [--state-file PATH]`

- Validates the pair, requires `MEMBERHUB_PG_URL` when PostgreSQL or dual is requested, writes the state file atomically (`--state-file` overrides `$MEMBERHUB_STATE_FILE`, default `<app>/data/backends.json`), prints a JSON line with the new state, exits `0`. Invalid pair or missing URL: exit `2` and leave the previous state untouched.

### 5. Concurrency and idempotency

- Concurrent `POST /leases/{lease_id}/invoices` for the same lease and period: exactly one invoice row, one `issue` audit row and one `invoice.issued` outbox row; every caller gets `200`/`201` with the same invoice ID. Sequential repeat returns `200` with the existing invoice.
- Concurrent `POST /invoices/{id}/pay`: exactly one `paid` transition, one `pay` audit row, one `invoice.paid` outbox row; every caller gets `200` with the same `paid_at`; paying an already-paid invoice returns `200` unchanged.
- This must hold in `postgres/postgres` under real parallel requests (row locks, unique constraints, atomic counter increments).

### 6. Pricing and data fidelity

Pricing is unchanged (see `pricing.py`): `Decimal` subtotal/discount with `ROUND_HALF_UP`, integer cents. The seed deliberately contains half-cent leases (`daily_rate_cents=110`, `unit_count=1`, member tier `gold` or `platinum`); float rounding or banker's rounding gives the wrong cents and fails. Every seeded row in all six tables must match between SQLite and PostgreSQL after backfill, including `payload` text, timestamps, dates, `NULL`s and counters.

## Running locally for self-checks

- Repo root (if Docker is available): `cd task && docker compose -f environment/docker-compose.yaml up -d --wait`, apply your own code under `environment/app` mounted at `/app`, then `docker compose -f environment/docker-compose.yaml exec -T app bash`. The `verifier` service is grading-only and not available to you.
- Single container (Harbor mode): the image ships PostgreSQL 16 (`MEMBERHUB_INTERNAL_PG=1` in the entrypoint starts a cluster, creates role/db `memberhub`, then runs the command). Export `MEMBERHUB_PG_URL=postgresql+psycopg://memberhub@127.0.0.1:5432/memberhub`, run `alembic -c alembic.ini upgrade head`, `python -m memberhub.ops.backfill`, `python -m memberhub.ops.cutover --read postgres --write dual`, then `uvicorn memberhub.main:app --port 8000`.
- `MEMBERHUB_NOW` fixes the clock, e.g. `2026-12-28T09:00:00Z`; grading sets it, so `paid_at`/`issued_at` are deterministic.

## Grading (hidden)

Fourteen pytest checks run in a clean container against `/app`: Alembic roundtrip, backfill report and idempotency, typed data fidelity and full SQLite↔PostgreSQL parity, dual-write consistency in all modes, rollback readability through the API and v1 `SqliteStore`, REST contract and validation parity across backends, half-cent pricing parity, concurrent pay and concurrent invoice issue, partial unique indexes/CHECK constraint rejections, and the final PostgreSQL-only cutover with native concurrency. An untouched baseline fails every check because the setup step (`alembic upgrade head`, backfill, cutover) does not exist yet.

## Rules

- Write the solution yourself under `/app`; MIT-compatible, no copied third-party code, no real personal/business data, no credentials or secrets anywhere.
- Do not modify `data/seed.sqlite` or the checked-in `data/memberhub.db` (the running copy is fine). Do not rely on internet access at grading time.
- The grader runs `alembic -c alembic.ini upgrade head`, `python -m memberhub.ops.backfill`, `python -m memberhub.ops.cutover --read postgres --write dual`, then pytest. Leave the workspace importable and bootable; keep v1 modules and endpoints working.
