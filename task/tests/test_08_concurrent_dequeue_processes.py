import multiprocessing as mp

from huey.storage import PostgresStorage

from conftest import PG_DSN, uid


def _proc_worker(prefix, out_queue):
    from huey.storage import PostgresStorage as PS
    storage = PS(name="mpq", dsn=PG_DSN, blocking=False, table_prefix=prefix)
    out = []
    try:
        while True:
            item = storage.dequeue()
            if item is None:
                break
            out.append(item)
    finally:
        storage.close()
        out_queue.put(out)


def test_concurrent_dequeue_processes_deliver_each_task_exactly_once():
    prefix = uid("f")
    total = 400
    producer = PostgresStorage(name="mpq", dsn=PG_DSN, blocking=False, table_prefix=prefix)
    expected = {("mp-%04d" % i).encode() for i in range(total)}
    for i in range(total):
        producer.enqueue(("mp-%04d" % i).encode())
    producer.close()

    ctx = mp.get_context("fork")
    out_queue = ctx.Queue()
    procs = [ctx.Process(target=_proc_worker, args=(prefix, out_queue)) for _ in range(4)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(40)
    assert all(p.exitcode == 0 for p in procs), [p.exitcode for p in procs]
    results = [out_queue.get(timeout=5) for _ in range(4)]
    flat = [item for part in results for item in part]
    assert len(flat) == total and set(flat) == expected, (len(flat), len(set(flat)))
    assert all(part for part in results), "all four consumers should get work"
