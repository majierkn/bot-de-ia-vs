"""Cria um backup consistente do banco SQLite do Ritmo."""

from __future__ import annotations

import argparse
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def backup_database(source: Path, destination: Path) -> Path:
    if not source.exists():
        raise FileNotFoundError(f"Banco de origem não encontrado: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(source) as source_connection, sqlite3.connect(destination) as target:
        source_connection.backup(target)
    return destination


def main() -> None:
    parser = argparse.ArgumentParser(description="Backup consistente do banco SQLite do Ritmo")
    parser.add_argument("--source", type=Path, default=Path("data/music_xp.sqlite3"))
    parser.add_argument("--destination", type=Path)
    args = parser.parse_args()
    destination = args.destination or Path("backups") / (
        f"music_xp-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.sqlite3"
    )
    print(backup_database(args.source, destination))


if __name__ == "__main__":
    main()
