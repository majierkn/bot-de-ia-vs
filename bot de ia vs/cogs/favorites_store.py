"""Favoritos de música persistidos por servidor e usuário."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from cogs.xp_store import DEFAULT_DATABASE


@dataclass(frozen=True, slots=True)
class FavoriteEntry:
    title: str
    url: str
    duration: int | None


class MusicFavoritesStore:
    def __init__(self, database_path: Path | str = DEFAULT_DATABASE) -> None:
        self.database_path = Path(database_path)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=10000")
        return connection

    def _initialize_sync(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS music_favorites (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    duration INTEGER,
                    created_at REAL NOT NULL DEFAULT (unixepoch()),
                    PRIMARY KEY (guild_id, user_id, url)
                )
                """
            )

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize_sync)

    def _toggle_sync(
        self,
        guild_id: int,
        user_id: int,
        title: str,
        url: str,
        duration: int | None,
    ) -> bool:
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                "SELECT 1 FROM music_favorites WHERE guild_id = ? AND user_id = ? AND url = ?",
                (guild_id, user_id, url),
            ).fetchone()
            if row is not None:
                connection.execute(
                    "DELETE FROM music_favorites WHERE guild_id = ? AND user_id = ? AND url = ?",
                    (guild_id, user_id, url),
                )
                return False
            connection.execute(
                """
                INSERT INTO music_favorites (guild_id, user_id, title, url, duration)
                VALUES (?, ?, ?, ?, ?)
                """,
                (guild_id, user_id, title, url, duration),
            )
            return True

    async def toggle(
        self,
        guild_id: int,
        user_id: int,
        title: str,
        url: str,
        duration: int | None,
    ) -> bool:
        return await asyncio.to_thread(self._toggle_sync, guild_id, user_id, title, url, duration)

    def _list_sync(self, guild_id: int, user_id: int, limit: int) -> list[FavoriteEntry]:
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT title, url, duration
                FROM music_favorites
                WHERE guild_id = ? AND user_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (guild_id, user_id, limit),
            ).fetchall()
        return [
            FavoriteEntry(
                title=str(row["title"]),
                url=str(row["url"]),
                duration=int(row["duration"]) if row["duration"] is not None else None,
            )
            for row in rows
        ]

    async def list(self, guild_id: int, user_id: int, limit: int = 25) -> list[FavoriteEntry]:
        return await asyncio.to_thread(self._list_sync, guild_id, user_id, limit)
