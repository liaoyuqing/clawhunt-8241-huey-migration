# Timing and token accounting

All times are wall-clock on the authoring host (Windows 11 + Docker Desktop, 2026-12-28, Asia/Shanghai). Token counts are recorded only where the runtime exposes them; see the limitation at the end.

## Session timeline (UTC+8)

| time | event |
|---|---|
| 16:54 | delivery session started (snapshot 16:51Z); session id written to session-id.txt |
| 17:07–17:18 | read requirements/proposal/skill refs; probed Docker/Python/network; first environment image build started 17:15:59, completed ~17:19 |
| 17:19–17:28 | wrote baseline app, ref solution, compose/Dockerfile, tests, instruction, task.toml; generated seed |
| ~17:27 | trial subagent launched (clean workspace) |
| 17:30–18:05 | reference/baseline/trial scenarios debugged and run (see table below) |
| ~17:56 | trial subagent finished (~28 min wall clock) |
| 18:05–… | mutation campaign (8 runs, sequential) and docs |

## Scenario wall-clock (from evidence/logs/*.json; verifier time parsed from pytest logs)

| scenario | mode | mutant | verifier exit | reward | scenario wall s | pytest summary |
|---|---|---|---|---|---|---|
| baseline | baseline |  | 1 | 0 | 25.4 | 14 errors in 8.52s |
| cp-M1 | reference |  | 0 | 1 | 262.8 | 14 passed in 210.70s (0:03:30) |
| cp-M2 | reference |  | 0 | 1 | 369.4 | 14 passed in 268.71s (0:04:28) |
| cp-M3 | reference |  | 0 | 1 | 299.0 | 14 passed in 208.10s (0:03:28) |
| cp-M4-empty | baseline |  | 1 | 0 | 38.7 | 14 errors in 8.73s |
| cp-M4-ref | reference |  | 0 | 1 | 204.5 | 14 passed in 131.25s (0:02:11) |
| mut-m1_drop_partial_where | mutant | m1_drop_partial_where | 1 | 0 | 129.6 | 1 failed, 13 passed in 104.96s (0:01:44) |
| mut-m2_backfill_no_idempotency | mutant | m2_backfill_no_idempotency | 1 | 0 | 69.0 | 14 errors in 16.49s |
| mut-m3_float_pricing | mutant | m3_float_pricing | 1 | 0 | 176.0 | 1 failed, 13 passed in 96.74s (0:01:36) |
| mut-m4_cutover_reads_old_store | mutant | m4_cutover_reads_old_store | 1 | 0 | 190.3 | 1 failed, 13 passed in 128.10s (0:02:08) |
| mut-m5_outbox_unique_removed | mutant | m5_outbox_unique_removed | 1 | 0 | 327.4 | 1 failed, 13 passed in 262.16s (0:04:22) |
| mut-m6_downgrade_leaves_tables | mutant | m6_downgrade_leaves_tables | 1 | 0 | 214.5 | 13 failed, 1 passed in 106.78s (0:01:46) |
| mut-m7_rename_contract_field | mutant | m7_rename_contract_field | 1 | 0 | 290.2 | 6 failed, 8 passed in 189.65s (0:03:09) |
| mut-m8_truncate_backfill | mutant | m8_truncate_backfill | 1 | 0 | 107.0 | 14 errors in 47.74s |
| ref1 | reference |  | 0 | 1 | 147.5 | 14 passed in 102.17s (0:01:42) |
| ref2 | reference |  | 0 | 1 | 160.1 | 14 passed in 107.27s (0:01:47) |
| ref3 | reference |  | 0 | 1 | 186.9 | 14 passed in 132.16s (0:02:12) |
| trial | app |  | 0 | 1 | 145.5 | 14 passed in 125.96s (0:02:05) |

Notes: scenario wall-clock includes `docker compose up --wait`, (for reference/mutant) `solve.sh`, app restart, and the verifier run; it excludes image build (first build ~4 min, cached rebuilds seconds) and excludes host-side scenario setup/prune (~2-8 s). The verifier pytest wall time is the number in the last column. N=3 reference reruns: 102.17 s, 107.27 s, 132.16 s. Trial grading: 125.96 s. Baseline (empty submission) fails at session setup in 8.52 s.

## Token accounting

| scope | tokens (input/output/total) | source |
|---|---|---|
| Author (delivery-8241 main agent) | not exposed to the agent; the harness does not surface per-turn or total usage | no usage API in this session |
| Model trial subagent (`deepseek-v4.1-flash-eco-1214`) | not exposed; the subagent completion message and `subagent` tool return no token counters | `list_agents`/message only |
| Mutants / verifier runs | n/a (no LLM calls; pytest + Docker only) | - |

**Limitation (honest record):** token consumption for the authoring session and the trial subagent could not be measured in this environment — neither the subagent API nor the host exposes token counters. Wall-clock durations and the exact commands/outputs are recorded instead. The task requirement asks for per-part token accounting including sub-agents and total tokens separately from elapsed time; the elapsed-time side is fully recorded above and in per-scenario logs, while token counts remain unavailable rather than estimated.

## Tool waits

- Docker build (first, cold): ~4 min (17:15:59 -> ~17:19). Cached rebuilds: <10 s.
- `docker compose up -d --wait` (PostgreSQL 16 + app health): ~8-15 s per scenario.
- Verifier pytest runs: see table. Largest single wait was the trial subagent (~28 min), during which authoring work continued in parallel.

