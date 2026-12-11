import sqlite3

from scripts.backup_data import backup_database


def test_backup_database_copies_all_sqlite_data(tmp_path) -> None:
    source = tmp_path / "source.sqlite3"
    destination = tmp_path / "backups" / "copy.sqlite3"
    with sqlite3.connect(source) as connection:
        connection.execute("CREATE TABLE values_table (value TEXT NOT NULL)")
        connection.execute("INSERT INTO values_table VALUES ('ritmo')")

    result = backup_database(source, destination)

    assert result == destination
    with sqlite3.connect(destination) as connection:
        assert connection.execute("SELECT value FROM values_table").fetchone() == ("ritmo",)
