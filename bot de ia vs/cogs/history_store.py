"""Histórico persistente das faixas reproduzidas por servidor."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from cogs.xp_store import DEFAULT_DATABASE


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    title: str
    url: str
    duration: int | None
    requester: str
    thumbnail: str | None
    played_at: float

    def to_dict(self) -> dict[str, object]:
        return {
            "title": self.title,
            "url": self.url,
            "duration": self.duration,
            "requester": self.requester,
            "thumbnail": self.thumbnail,
            "playedAt": self.played_at,
        }


@dataclass(frozen=True, slots=True)
class HistoryStats:
    total_plays: int
    unique_tracks: int
    popular: list[dict[str, object]]

    def to_dict(self) -> dict[str, object]:
        return {
            "totalPlays": self.total_plays,
            "uniqueTracks": self.unique_tracks,
            "popular": self.popular,
        }


class MusicHistoryStore:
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
                CREATE TABLE IF NOT EXISTS music_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    duration INTEGER,
                    requester TEXT NOT NULL,
                    thumbnail TEXT,
                    played_at REAL NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS music_history_guild_time "
                "ON music_history (guild_id, played_at DESC)"
            )

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize_sync)

    def _record_sync(
        self,
        guild_id: int,
        title: str,
        url: str,
        duration: int | None,
        requester: str,
        thumbnail: str | None,
    ) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """
                INSERT INTO music_history
                    (guild_id, title, url, duration, requester, thumbnail, played_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (guild_id, title, url, duration, requester, thumbnail, time.time()),
            )
            connection.execute(
                """
                DELETE FROM music_history
                WHERE guild_id = ? AND id NOT IN (
                    SELECT id FROM music_history
                    WHERE guild_id = ? ORDER BY played_at DESC LIMIT 500
                )
                """,
                (guild_id, guild_id),
            )

    async def record(
        self,
        guild_id: int,
        title: str,
        url: str,
        duration: int | None,
        requester: str,
        thumbnail: str | None,
    ) -> None:
        await asyncio.to_thread(
            self._record_sync,
            guild_id,
            title,
            url,
            duration,
            requester,
            thumbnail,
        )

    def _recent_sync(self, guild_id: int, limit: int) -> list[HistoryEntry]:
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT title, url, duration, requester, thumbnail, played_at
                FROM music_history
                WHERE guild_id = ?
                ORDER BY played_at DESC
                LIMIT ?
                """,
                (guild_id, limit),
            ).fetchall()
        return [
            HistoryEntry(
                title=str(row["title"]),
                url=str(row["url"]),
                duration=int(row["duration"]) if row["duration"] is not None else None,
                requester=str(row["requester"]),
                thumbnail=str(row["thumbnail"]) if row["thumbnail"] else None,
                played_at=float(row["played_at"]),
            )
            for row in rows
        ]

    async def recent(self, guild_id: int, limit: int = 25) -> list[HistoryEntry]:
        if not 1 <= limit <= 100:
            raise ValueError("limit precisa estar entre 1 e 100")
        return await asyncio.to_thread(self._recent_sync, guild_id, limit)

    def _stats_sync(self, guild_id: int, limit: int) -> HistoryStats:
        with closing(self._connect()) as connection, connection:
            totals = connection.execute(
                """
                SELECT COUNT(*) AS total_plays, COUNT(DISTINCT url) AS unique_tracks
                FROM music_history WHERE guild_id = ?
                """,
                (guild_id,),
            ).fetchone()
            rows = connection.execute(
                """
                SELECT title, url, COUNT(*) AS plays, MAX(played_at) AS last_played
                FROM music_history
                WHERE guild_id = ?
                GROUP BY url, title
                ORDER BY plays DESC, last_played DESC
                LIMIT ?
                """,
                (guild_id, limit),
            ).fetchall()
        return HistoryStats(
            total_plays=int(totals["total_plays"]),
            unique_tracks=int(totals["unique_tracks"]),
            popular=[
                {
                    "title": str(row["title"]),
                    "url": str(row["url"]),
                    "plays": int(row["plays"]),
                    "lastPlayed": float(row["last_played"]),
                }
                for row in rows
            ],
        )

    async def stats(self, guild_id: int, limit: int = 10) -> HistoryStats:
        if not 1 <= limit <= 50:
            raise ValueError("limit precisa estar entre 1 e 50")
        return await asyncio.to_thread(self._stats_sync, guild_id, limit)
