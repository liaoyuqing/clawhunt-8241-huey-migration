import sqlite3
import subprocess
import sys

from conftest import (
    SQLITE_PATH, cli_env, create_member, pg_rows, set_state, sqlite_rows,
)


def test_rollback_to_sqlite_keeps_dual_written_rows_readable(client):
    try:
        member = create_member(client, "Rollback Probe", tier="platinum")
        assert member["id"] == "M-002503"

        set_state("sqlite", "sqlite")
        got = client.get(f"/members/{member['id']}")
        assert got.status_code == 200 and got.json()["tier"] == "platinum"
        assert sqlite_rows("members") == pg_rows("members")

        con = sqlite3.connect(SQLITE_PATH)
        try:
            assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            con.close()

        # the untouched v1 SqliteStore code path can still read the rolled-back DB
        code = (
            "from memberhub.v1_store import SqliteStore; "
            "from memberhub.config import sqlite_db_url; "
            "s = SqliteStore(sqlite_db_url()); "
            "print(s.get_member('M-002503')['name'])"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code], cwd="/app", env=cli_env(),
            capture_output=True, text=True, timeout=90,
        )
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == "Rollback Probe"
    finally:
        set_state("postgres", "dual")
