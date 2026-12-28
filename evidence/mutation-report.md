# Mutation testing report

Campaign: `python tools/run_mutants.py` (8 independent scenarios; each = fresh app copy + fresh PostgreSQL 16 volume; reference solution applied, then one mutant transform, app restarted when the mutated module is imported at runtime).

Result: **8/8 mutants killed** (every killed run had verifier exit != 0 and reward 0).

| # | mutant | file | description | expected killer | actual result | reward | killed |
|---|---|---|---|---|---|---|---|
| M1 | `m1_drop_partial_where` | `migrations/versions/0001_v2_schema.py` | Drop WHERE deleted_at IS NULL from the live-period unique index (soft-deleted duplicates become impossible / index no longer partial) | test_13_constraints | test_13_constraints.py | 0 | YES |
| M2 | `m2_backfill_no_idempotency` | `memberhub/ops/backfill.py` | Backfill loses ON CONFLICT DO NOTHING, so a second run fails on duplicate keys | test_03_backfill_report (and fixture re-run) | all 14 checks errored at session setup (backfill rerun fails) | 0 | YES |
| M3 | `m3_float_pricing` | `memberhub/pricing.py` | Replace Decimal ROUND_HALF_UP discount with binary float round() (banker's rounding) | test_09_pricing_half_cent | test_09_pricing_half_cent.py | 0 | YES |
| M4 | `m4_cutover_reads_old_store` | `memberhub/stores.py` | Read backend ignores postgres and always reads the old SQLite store | test_14_full_cutover | test_14_full_cutover.py | 0 | YES |
| M5 | `m5_outbox_unique_removed` | `migrations/versions/0001_v2_schema.py` | Remove uniqueness from the outbox dedupe index | test_13_constraints | test_13_constraints.py | 0 | YES |
| M6 | `m6_downgrade_leaves_tables` | `migrations/versions/0001_v2_schema.py` | downgrade base forgets to drop audit_events, outbox_events and counters | test_02_alembic_roundtrip | test_02_alembic_roundtrip.py, test_03_backfill_report.py, test_04_data_fidelity.py, test_05_full_parity.py, test_06_dual_write.py, test_07_rollback.py, test_08_rest_contract.py, test_09_pricing_half_cent.py, test_10_concurrent_pay.py, test_11_concurrent_issue.py, test_12_audit_outbox_parity.py, test_13_constraints.py, test_14_full_cutover.py | 0 | YES |
| M7 | `m7_rename_contract_field` | `memberhub/service.py` | Rename the invoice payload field amount_cents to amount | test_08_rest_contract (and test_14) | test_08_rest_contract.py, test_09_pricing_half_cent.py, test_10_concurrent_pay.py, test_11_concurrent_issue.py, test_12_audit_outbox_parity.py, test_14_full_cutover.py | 0 | YES |
| M8 | `m8_truncate_backfill` | `memberhub/ops/backfill.py` | Backfill silently truncates audit_events to 2500 rows | test_03_backfill_report / test_05_full_parity | all 14 checks errored at session setup (backfill rerun fails) | 0 | YES |

## Per-mutant run notes

- `m1_drop_partial_where`: scenario `mut-m1_drop_partial_where`, harness_exit=1, pytest summary: `1 failed, 13 passed in 104.96s (0:01:44)`, wall 135.1s; log `evidence/logs/mut-m1_drop_partial_where.log`, verifier log `evidence/verifier-logs/mut-m1_drop_partial_where/pytest.log`, diff `mutants/diffs/m1_drop_partial_where.patch`.
- `m2_backfill_no_idempotency`: scenario `mut-m2_backfill_no_idempotency`, harness_exit=1, pytest summary: `14 errors in 16.49s`, wall 72.2s; log `evidence/logs/mut-m2_backfill_no_idempotency.log`, verifier log `evidence/verifier-logs/mut-m2_backfill_no_idempotency/pytest.log`, diff `mutants/diffs/m2_backfill_no_idempotency.patch`.
- `m3_float_pricing`: scenario `mut-m3_float_pricing`, harness_exit=1, pytest summary: `1 failed, 13 passed in 96.74s (0:01:36)`, wall 183.1s; log `evidence/logs/mut-m3_float_pricing.log`, verifier log `evidence/verifier-logs/mut-m3_float_pricing/pytest.log`, diff `mutants/diffs/m3_float_pricing.patch`.
- `m4_cutover_reads_old_store`: scenario `mut-m4_cutover_reads_old_store`, harness_exit=1, pytest summary: `1 failed, 13 passed in 128.10s (0:02:08)`, wall 200.6s; log `evidence/logs/mut-m4_cutover_reads_old_store.log`, verifier log `evidence/verifier-logs/mut-m4_cutover_reads_old_store/pytest.log`, diff `mutants/diffs/m4_cutover_reads_old_store.patch`.
- `m5_outbox_unique_removed`: scenario `mut-m5_outbox_unique_removed`, harness_exit=1, pytest summary: `1 failed, 13 passed in 262.16s (0:04:22)`, wall 345.5s; log `evidence/logs/mut-m5_outbox_unique_removed.log`, verifier log `evidence/verifier-logs/mut-m5_outbox_unique_removed/pytest.log`, diff `mutants/diffs/m5_outbox_unique_removed.patch`.
- `m6_downgrade_leaves_tables`: scenario `mut-m6_downgrade_leaves_tables`, harness_exit=1, pytest summary: `13 failed, 1 passed in 106.78s (0:01:46)`, wall 229.8s; log `evidence/logs/mut-m6_downgrade_leaves_tables.log`, verifier log `evidence/verifier-logs/mut-m6_downgrade_leaves_tables/pytest.log`, diff `mutants/diffs/m6_downgrade_leaves_tables.patch`.
- `m7_rename_contract_field`: scenario `mut-m7_rename_contract_field`, harness_exit=1, pytest summary: `6 failed, 8 passed in 189.65s (0:03:09)`, wall 299.7s; log `evidence/logs/mut-m7_rename_contract_field.log`, verifier log `evidence/verifier-logs/mut-m7_rename_contract_field/pytest.log`, diff `mutants/diffs/m7_rename_contract_field.patch`.
- `m8_truncate_backfill`: scenario `mut-m8_truncate_backfill`, harness_exit=1, pytest summary: `14 errors in 47.74s`, wall 114.4s; log `evidence/logs/mut-m8_truncate_backfill.log`, verifier log `evidence/verifier-logs/mut-m8_truncate_backfill/pytest.log`, diff `mutants/diffs/m8_truncate_backfill.patch`.

## Reading of the results

- M1 (partial-index predicate removed) and M5 (outbox dedupe uniqueness removed) are only observable after the Alembic downgrade/upgrade cycle that test_02 performs; both are killed in test_13 with SQLSTATE 23505/23514 expectations.
- M2 and M8 break idempotency/verification and are caught at the first backfill re-run (session setup errors, all 14 checks fail).
- M3 is caught only by the half-cent pricing test (gold 3-day 330/17/313, platinum 6-day 660/83/577) — float banker rounding yields 16/82 instead of 17/83.
- M4 is caught by test_14: after the full cutover, reads still come from the frozen SQLite store and the PostgreSQL-only member is invisible.
- M6 is caught by test_02 (downgrade base must remove all six tables).
- M7 is caught by test_08/test_14 (invoice payload loses `amount_cents`).
- No mutant survived; there is no known assertion gap for these 8 mutations. The suite is not claimed to be exhaustive against arbitrary other mutations.
