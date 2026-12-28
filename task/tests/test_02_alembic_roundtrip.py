import sys

from conftest import pg_scalar, run_cli, set_state, wait_health
from conftest import prepared_environment  # noqa: F401 - ensures ordering

TABLES = ["members", "leases", "invoices", "audit_events", "outbox_events", "counters"]


def test_alembic_upgrade_idempotent_and_downgrade_roundtrip(prepared_environment):
    # a second upgrade must be a no-op
    run_cli(["alembic", "-c", "alembic.ini", "upgrade", "head"])
    assert pg_scalar("SELECT version_num FROM alembic_version") == "0001_v2_schema"

    run_cli(["alembic", "-c", "alembic.ini", "downgrade", "base"])
    assert pg_scalar("SELECT count(*) FROM alembic_version") == 0
    for table in TABLES:
        assert pg_scalar("SELECT to_regclass('public.%s')" % table) is None, table

    run_cli(["alembic", "-c", "alembic.ini", "upgrade", "head"])
    for table in TABLES:
        assert pg_scalar("SELECT to_regclass('public.%s')" % table) is not None, table
    assert pg_scalar("SELECT version_num FROM alembic_version") == "0001_v2_schema"

    # restore the migrated data and runtime state for the rest of the suite
    run_cli([sys.executable, "-m", "memberhub.ops.backfill"])
    run_cli([sys.executable, "-m", "memberhub.ops.cutover", "--read", "postgres", "--write", "dual"])
    wait_health("postgres", "dual")
    assert pg_scalar("SELECT count(*) FROM members") == 2500
    assert pg_scalar("SELECT count(*) FROM audit_events") == 5000
    assert pg_scalar("SELECT count(*) FROM outbox_events") == 5000
