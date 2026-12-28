"""Generate the deterministic Huey 3.0.3 SQLite queue state used as the legacy
database for the migration task.

Every row is written through the real `SqliteStorage` methods (enqueue,
add_to_schedule, put_data, incr) -- no hand-written INSERTs. Payloads are
opaque synthetic bytes (seed 20261228); no real user data or credentials.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
from datetime import datetime, timedelta, timezone

APP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")
sys.path.insert(0, APP_DIR)

from huey.storage import SqliteStorage  # noqa: E402

SEED = 20261228
REF = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)
QUEUES = {
    # queue: (pending, scheduled, kv, priority choices)
    "app": (420, 90, 160, [0, 0, 0, 0, 0, 0, 5, 5, -2, 10]),
    "reports": (60, 30, 40, [0, 0, 5, -2]),
}


def generate(out_path: str) -> dict:
    if os.path.exists(out_path):
        os.unlink(out_path)
    rng = random.Random(SEED)
    summary = {"seed": SEED, "counts": {}}
    for qidx, (queue, (n_pending, n_sched, n_kv, prios)) in enumerate(QUEUES.items()):
        storage = SqliteStorage(name=queue, filename=out_path)
        for i in range(n_pending):
            p = prios[(i * 7 + qidx) % len(prios)]
            payload = json.dumps({"queue": queue, "seq": i, "kind": "task",
                                  "nonce": rng.getrandbits(64)}, sort_keys=True).encode()
            storage.enqueue(payload, priority=p)
        for i in range(n_sched):
            # 1/3 already due at REF, 2/3 in the future (ordered by timestamp).
            delta = timedelta(minutes=-45 + 3 * i) if i < n_sched // 3 else timedelta(minutes=5 + 4 * i)
            ts = REF + delta
            payload = json.dumps({"queue": queue, "seq": i, "kind": "scheduled",
                                  "nonce": rng.getrandbits(64)}, sort_keys=True).encode()
            storage.add_to_schedule(payload, ts)
        for i in range(n_kv):
            kind = "result" if i % 2 == 0 else ("lock" if i % 5 == 0 else "meta")
            key = ("huey:result:%s:%04d" if kind == "result" else
                   "huey:lock:%s:%04d" if kind == "lock" else "meta:%s:%04d") % (queue, i)
            value = json.dumps({"kind": kind, "seq": i, "nonce": rng.getrandbits(64),
                                "queue": queue}, sort_keys=True).encode()
            storage.put_data(key.encode(), value, is_result=(kind == "result"))
        storage.incr(b"task-rate", 37 + qidx)
        storage.incr(b"retries", 12 + qidx * 3)
        storage.incr(b"retries", 5)
        storage.close()
    import sqlite3
    conn = sqlite3.connect(out_path)
    try:
        for table in ("task", "schedule", "kv", "counter"):
            summary["counts"][table] = conn.execute(f"select count(*) from {table}").fetchone()[0]
    finally:
        conn.close()
    summary["sha256"] = hashlib.sha256(open(out_path, "rb").read()).hexdigest()
    summary["bytes"] = os.path.getsize(out_path)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=os.path.join(APP_DIR, "data", "seed_huey.sqlite"))
    args = parser.parse_args()
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    print(json.dumps(generate(args.out), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())