from conftest import sqlite_rows, pg_rows, table_digest, TABLE_ORDER


def test_every_row_in_six_tables_matches_between_sqlite_and_postgres():
    for table in TABLE_ORDER:
        src, tgt = sqlite_rows(table), pg_rows(table)
        assert len(src) == len(tgt), table
        assert src == tgt, f"row-level mismatch in {table}"
        assert table_digest(table, src) == table_digest(table, tgt), table
