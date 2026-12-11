"""Persistência da fila pendente por servidor."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from cogs.xp_store import DEFAULT_DATABASE

MAX_PERSISTED_QUEUE = 100


@dataclass(frozen=True, slots=True)
class QueueEntry:
    title: str
    url: str
    duration: int | None
    requester: str
    requester_id: int
    thumbnail: str | None


class MusicQueueStore:
    def __init__(self, database_path: Path = DEFAULT_DATABASE) -> None:
        self.database_path = database_path

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=10000")
        return connection

    @staticmethod
    def _create_table(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS music_queue (
                guild_id INTEGER NOT NULL,
                position INTEGER NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                duration INTEGER,
                requester TEXT NOT NULL,
                requester_id INTEGER NOT NULL,
                thumbnail TEXT,
                PRIMARY KEY (guild_id, position)
            )
            """
        )

    def _initialize_sync(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.execute("PRAGMA journal_mode=WAL")
            self._create_table(connection)

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize_sync)

    def _replace_sync(self, guild_id: int, entries: list[QueueEntry]) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        limited = entries[:MAX_PERSISTED_QUEUE]
        with closing(self._connect()) as connection, connection:
            self._create_table(connection)
            connection.execute("DELETE FROM music_queue WHERE guild_id = ?", (guild_id,))
            connection.executemany(
                """
                INSERT INTO music_queue (
                    guild_id, position, title, url, duration, requester, requester_id, thumbnail
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        guild_id,
                        position,
                        entry.title,
                        entry.url,
                        entry.duration,
                        entry.requester,
                        entry.requester_id,
                        entry.thumbnail,
                    )
                    for position, entry in enumerate(limited, start=1)
                ],
            )

    async def replace(self, guild_id: int, entries: list[QueueEntry]) -> None:
        await asyncio.to_thread(self._replace_sync, guild_id, entries)

    def _load_sync(self, guild_id: int) -> list[QueueEntry]:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            self._create_table(connection)
            rows = connection.execute(
                "SELECT * FROM music_queue WHERE guild_id = ? ORDER BY position LIMIT ?",
                (guild_id, MAX_PERSISTED_QUEUE),
            ).fetchall()
        return [
            QueueEntry(
                title=str(row["title"]),
                url=str(row["url"]),
                duration=int(row["duration"]) if row["duration"] is not None else None,
                requester=str(row["requester"]),
                requester_id=int(row["requester_id"]),
                thumbnail=row["thumbnail"],
            )
            for row in rows
        ]

    async def load(self, guild_id: int) -> list[QueueEntry]:
        return await asyncio.to_thread(self._load_sync, guild_id)
