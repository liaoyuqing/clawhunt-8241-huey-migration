# Timing and token accounting — Huey rework (pid 8241 v2)

All times are wall-clock on the authoring host (Windows + Docker Desktop, Asia/Shanghai). Token counts are recorded only where the runtime exposes them; see the limitation at the end.

## Timeline (UTC+8)

| time | event |
|---|---|
| 12-28 21:42-22:08 | lead rejected v1 precheck (synthetic provenance + low difficulty); rework feasibility, candidate repos probed, Huey chosen as real upstream project |
| 12-28 22:08-22:30 | Huey 3.0.3/3.2.0 tags inspected (lead corrected target to 3.2.0); baseline tree + real-engine seed generator + reference solution + 24 hidden checks written |
| 12-28 22:30-22:43 | instruction/Dockerfile/compose/harness/12 mutants written; image built; trial subagent #1 launched on clean baseline+instruction |
| 12-28 22:43-23:33 | trial #1 (~50 min); reference debugged to 24/24 (ref4 115s, ref6 157s under load); 12-mutant campaign (m9 survived); trial #1 graded 23/24 (test_14 wrapper-format assertion only) |
| 12-28 23:35-23:59 | test_14 relaxed (lead approved); task strengthened: prepare sequence pre-seeding, live-superset backfill verification/projection, dual legacy-baseline reconciliation, rewritten test_13/test_23, fresh read-path checks in test_20, M0-M6 checkpoints; trial #2 launched 23:43; ref10 24/24 (180s); baseline 15 collection errors |
| 12-29 00:00-00:22 | mutant campaign restarted (m1-m4 killed) then authoring session interrupted at m5; trial #2 files finished ~23:57 |
| 12-29 04:47-05:45 | resumed after lead ping; trial #2 graded 23/24 (genuine test_13 dual incr parity gap); full 12-mutant campaign rerun: 12/12 killed |
| 12-29 05:45-06:40 | ref11 clean rerun 24/24 (236s); checkpoints M1-M6 rerun; throughput budgets raised to 240s and transient-DB retry added to tests after cp-M1/cp-M2 host-load flakes |
| 12-29 06:40-07:10 | final evidence regenerated; repo-queue push to new repo; body lint/draft; anonymous verification; REVIEW/HANDOFF/assets |

## Scenario wall-clock (from evidence/logs/*.json; pytest summary from evidence/verifier-logs/*/pytest.log)

| scenario | mode | mutant | verifier exit | reward | scenario wall s | pytest summary |
|---|---|---|---|---|---|---|
| baseline | baseline |  | 2 | 0 | 19.7 | 15 errors in 3.46s |
| cp-M1 | reference |  | 0 | 1 | 234.1 | 24 passed in 186.82s (0:03:06) |
| cp-M2 | reference |  | 0 | 1 | 182.6 | 24 passed in 155.48s (0:02:35) |
| cp-M3 | reference |  | 0 | 1 | 93.9 | 24 passed in 83.54s (0:01:23) |
| cp-M4 | reference |  | 0 | 1 | 83.0 | 24 passed in 72.86s (0:01:12) |
| cp-M5-empty | baseline |  | 2 | 0 | 13.8 | 15 errors in 1.54s |
| cp-M5-ref | reference |  | 0 | 1 | 131.8 | 24 passed in 117.91s (0:01:57) |
| mut-m10_cutover_no_pair_validation | mutant | m10_cutover_no_pair_validation | 1 | 0 | 297.6 | 1 failed, 23 passed in 268.25s (0:04:28) |
| mut-m11_put_if_empty_overwrites | mutant | m11_put_if_empty_overwrites | 1 | 0 | 287.2 | 2 failed, 22 passed in 243.39s (0:04:03) |
| mut-m12_incr_overwrites | mutant | m12_incr_overwrites | 1 | 0 | 419.9 | 5 failed, 19 passed in 374.24s (0:06:14) |
| mut-m1_dequeue_no_skip_locked | mutant | m1_dequeue_no_skip_locked | 1 | 0 | 186.1 | 1 failed, 23 passed in 164.68s (0:02:44) |
| mut-m2_no_pg_notify | mutant | m2_no_pg_notify | 1 | 0 | 229.2 | 1 failed, 23 passed in 200.25s (0:03:20) |
| mut-m3_priority_ascending | mutant | m3_priority_ascending | 1 | 0 | 275.6 | 2 failed, 22 passed in 247.29s (0:04:07) |
| mut-m4_schedule_time_shift | mutant | m4_schedule_time_shift | 1 | 0 | 397.6 | 7 failed, 17 passed in 345.77s (0:05:45) |
| mut-m5_backfill_no_on_conflict | mutant | m5_backfill_no_on_conflict | 1 | 0 | 261.9 | 3 failed, 21 passed in 230.05s (0:03:50) |
| mut-m6_backfill_sequence_not_advanced | mutant | m6_backfill_sequence_not_advanced | 1 | 0 | 151.4 | 2 failed, 22 passed in 126.66s (0:02:06) |
| mut-m7_backfill_truncates_kv | mutant | m7_backfill_truncates_kv | 1 | 0 | 164.3 | 2 failed, 22 passed in 143.76s (0:02:23) |
| mut-m8_dual_skips_postgres | mutant | m8_dual_skips_postgres | 1 | 0 | 198.3 | 6 failed, 18 passed in 178.64s (0:02:58) |
| mut-m9_read_always_sqlite | mutant | m9_read_always_sqlite | 1 | 0 | 388.5 | 2 failed, 22 passed in 349.69s (0:05:49) |
| ref1 | reference |  | 1 | 0 | 217.7 | 12 failed, 12 passed, 1 warning in 104.85s (0:01:44) |
| ref10 | reference |  | 0 | 1 | 198.0 | 24 passed in 180.40s (0:03:00) |
| ref11 | reference |  | 0 | 1 | 264.5 | 24 passed in 236.28s (0:03:56) |
| ref2 | reference |  | 1 | 0 | 136.0 | 5 failed, 19 passed in 118.77s (0:01:58) |
| ref3 | reference |  | 1 | 0 | 123.5 | 1 failed, 23 passed in 109.97s (0:01:49) |
| ref4 | reference |  | 0 | 1 | 128.7 | 24 passed in 115.03s (0:01:55) |
| ref5 | reference |  | 1 | 0 | 184.7 | 1 failed, 23 passed in 157.21s (0:02:37) |
| ref6 | reference |  | 0 | 1 | 178.6 | 24 passed in 157.35s (0:02:37) |
| ref7 | reference |  | 1 | 0 | 210.6 | 1 failed, 24 passed in 177.38s (0:02:57) |
| ref8 | reference |  | 1 | 0 | 191.7 | 1 failed, 23 passed in 172.63s (0:02:52) |
| ref9 | reference |  | 1 | 0 | 155.1 | 1 failed, 23 passed in 139.14s (0:02:19) |
| trial | app |  | 1 | 0 | 141.3 | 1 failed, 23 passed in 121.45s (0:02:01) |
| trial2 | app |  | 1 | 0 | 168.1 | 1 failed, 23 passed in 146.65s (0:02:26) |

Notes: scenario wall-clock includes compose up --wait, `solve.sh` (reference/mutant), mutant transform, and the verifier run; it excludes the first image build (~1.5 min on the authoring host) and host-side copy/prune. The verifier pytest wall time is the last column. Baseline (untouched 3.0.3) fails at collection with reward 0. Two clean final reference runs: ref10 24/24 in 180.40s, ref11 24/24 in 236.28s; checkpoints M1-M5 each re-ran a fresh reference scenario 24/24. Trial 1 (old spec) 23/24; trial 2 (strengthened spec) 23/24; both 1-failure outcomes documented in evidence/trial/.

## Token accounting

| scope | tokens (input/output/total) | source |
|---|---|---|
| Author (delivery-8241 main agent) | not exposed to the agent; the harness does not surface per-turn or total usage | no usage API in this session |
| Model trial subagent (`deepseek-v4.1-flash-eco-1214`) | not exposed; the subagent completion message and `subagent` tool return no token counters | `list_agents`/message only |
| Mutants / verifier runs | n/a (no LLM calls; pytest + Docker only) | - |

**Limitation (honest record):** token consumption for the authoring session and the trial subagent could not be measured in this environment — neither the subagent API nor the host exposes token counters. Wall-clock durations, attempts and exact outputs are recorded instead; token counts remain unavailable rather than estimated.

## Tool waits

- Docker image build (cold, psycopg[binary]+pytest): ~1.5 min; later runs reuse the image (`--skip-build`).
- `docker compose up -d --wait` for postgres:16: ~4-8 s per scenario.
- Verifier pytest runs: see table (typically 110-160 s under load; 24 checks including 8-thread / 4-process concurrency and bulk throughput).
- Trial subagent ran ~50 min in parallel while ref6/mutants used the host; timings above that overlap are under load.

