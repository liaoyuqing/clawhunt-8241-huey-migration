# Reproducibility: clean reruns

Generated 2026-12-28 from kept scenario workspaces.

## Backfill report comparison

| scenario | report sha256 | members digest | audit digest | status |
|---|---|---|---|---|
| ref1 | ac6c0a732010433c... | 3c494be6ef428b64... | 9300967906f981f0... | ok |
| ref2 | ac6c0a732010433c... | 3c494be6ef428b64... | 9300967906f981f0... | ok |
| ref3 | ac6c0a732010433c... | 3c494be6ef428b64... | 9300967906f981f0... | ok |
| trial | f1540c34d9ce6f77... | 3c494be6ef428b64... | 9300967906f981f0... | ok |

ref1 vs ref2 per-table count+digest equality: **True**

## Verifier summaries

- baseline: 14 errors in 8.52s
- ref1: 14 passed in 102.17s (0:01:42)
- ref2: 14 passed in 107.27s (0:01:47)
- ref3: 14 passed in 132.16s (0:02:12)
- trial: 14 passed in 125.96s (0:02:05)

The three reference runs all used fixed clock MEMBERHUB_NOW=2026-12-28T09:00:00Z, the same pinned images and the same seed; test wall-time varies only with host load (102-132 s), all 14 checks pass each time. `ref3` is the run with the reference solution hidden from the app container.
