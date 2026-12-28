import subprocess
import sys
import threading

from conftest import Case, PG_DSN, assert_parity, cli_env, now, pg_rows, run_cli, sqlite_rows


def test_backfill_is_safe_while_dual_writes_are_in_flight():
    case = Case("onc").copy_seed()
    proc = run_cli(["prepare", "--sqlite", case.sqlite, "--pg-dsn", PG_DSN,
                    "--table-prefix", case.prefix])
    assert proc.returncode == 0
    case.cutover("sqlite", "dual")

    errors = []
    started = threading.Event()

    def writer():
        from huey.migration import open_storage
        st = open_storage(name="app", sqlite_path=case.sqlite, pg_dsn=PG_DSN,
                          state_path=case.state, table_prefix=case.prefix)
        started.set()
        try:
            for i in range(120):
                try:
                    st.enqueue(("live-%04d" % i).encode(), priority=i % 3)
                    st.add_to_schedule(("ls-%04d" % i).encode(), now())
                    st.put_data(("lk-%04d" % i).encode(), ("lv-%04d" % i).encode())
                    st.incr(b"live-counter", 1)
                except Exception as exc:  # noqa: BLE001
                    errors.append(repr(exc))
                    break
        finally:
            st.close()

    thread = threading.Thread(target=writer)
    thread.start()
    started.wait(5)
    bf = subprocess.run([sys.executable, "-m", "huey.migration", "backfill", "--sqlite", case.sqlite,
                         "--pg-dsn", PG_DSN, "--table-prefix", case.prefix, "--report", case.report],
                        cwd="/app", env=cli_env(), capture_output=True, text=True, timeout=120)
    thread.join(60)
    assert not thread.is_alive()
    assert not errors, errors
    assert bf.returncode == 0, bf.stderr[-800:]
    assert case.report_json()["status"] == "ok"

    case.backfill()
    assert case.report_json()["status"] == "ok"
    assert_parity(case.sqlite, case.prefix)
    live_sqlite = [r for r in sqlite_rows(case.sqlite, "task") if r["id"] > 480]
    live_pg = [r for r in pg_rows(case.prefix, "task") if r["id"] > 480]
    assert live_sqlite == live_pg and len(live_pg) >= 1
    seed_src = [r for r in sqlite_rows(case.sqlite, "task") if r["id"] == 1][0]
    seed_pg = [r for r in pg_rows(case.prefix, "task") if r["id"] == 1][0]
    assert seed_src == seed_pg
    assert pg_rows(case.prefix, "counter") == sqlite_rows(case.sqlite, "counter")
    assert any(r["key"] == "live-counter" and r["value"] == 120 for r in pg_rows(case.prefix, "counter"))
