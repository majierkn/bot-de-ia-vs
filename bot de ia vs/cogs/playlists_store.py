"""Playlists persistentes por servidor e usuário."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from cogs.xp_store import DEFAULT_DATABASE


@dataclass(frozen=True, slots=True)
class PlaylistSummary:
    name: str
    track_count: int


@dataclass(frozen=True, slots=True)
class PlaylistTrack:
    title: str
    url: str
    duration: int | None
    thumbnail: str | None


class MusicPlaylistsStore:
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
                CREATE TABLE IF NOT EXISTS music_playlists (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    created_at REAL NOT NULL DEFAULT (unixepoch()),
                    updated_at REAL NOT NULL DEFAULT (unixepoch()),
                    UNIQUE (guild_id, user_id, name)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS music_playlist_tracks (
                    playlist_id INTEGER NOT NULL REFERENCES music_playlists(id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    duration INTEGER,
                    thumbnail TEXT,
                    PRIMARY KEY (playlist_id, position)
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS music_playlists_owner "
                "ON music_playlists (guild_id, user_id, updated_at DESC)"
            )

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize_sync)

    def _save_sync(
        self,
        guild_id: int,
        user_id: int,
        name: str,
        tracks: list[PlaylistTrack],
    ) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute(
                """
                INSERT INTO music_playlists (guild_id, user_id, name)
                VALUES (?, ?, ?)
                ON CONFLICT (guild_id, user_id, name)
                DO UPDATE SET updated_at = unixepoch()
                """,
                (guild_id, user_id, name),
            )
            playlist = connection.execute(
                "SELECT id FROM music_playlists WHERE guild_id = ? AND user_id = ? AND name = ?",
                (guild_id, user_id, name),
            ).fetchone()
            if playlist is None:
                raise sqlite3.IntegrityError("playlist was not created")
            playlist_id = int(playlist["id"])
            connection.execute(
                "DELETE FROM music_playlist_tracks WHERE playlist_id = ?",
                (playlist_id,),
            )
            connection.executemany(
                """
                INSERT INTO music_playlist_tracks
                    (playlist_id, position, title, url, duration, thumbnail)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (playlist_id, position, track.title, track.url, track.duration, track.thumbnail)
                    for position, track in enumerate(tracks, start=1)
                ],
            )

    async def save(
        self,
        guild_id: int,
        user_id: int,
        name: str,
        tracks: list[PlaylistTrack],
    ) -> None:
        if not tracks:
            raise ValueError("a playlist precisa ter pelo menos uma faixa")
        if len(tracks) > 100:
            raise ValueError("a playlist aceita no máximo 100 faixas")
        normalized_name = name.strip()
        if not normalized_name:
            raise ValueError("o nome da playlist não pode ficar vazio")
        await asyncio.to_thread(self._save_sync, guild_id, user_id, normalized_name, tracks)

    def _list_sync(self, guild_id: int, user_id: int) -> list[PlaylistSummary]:
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT p.name, COUNT(t.position) AS track_count
                FROM music_playlists AS p
                LEFT JOIN music_playlist_tracks AS t ON t.playlist_id = p.id
                WHERE p.guild_id = ? AND p.user_id = ?
                GROUP BY p.id, p.name
                ORDER BY p.updated_at DESC, p.name COLLATE NOCASE
                """,
                (guild_id, user_id),
            ).fetchall()
        return [PlaylistSummary(str(row["name"]), int(row["track_count"])) for row in rows]

    async def list(self, guild_id: int, user_id: int) -> list[PlaylistSummary]:
        return await asyncio.to_thread(self._list_sync, guild_id, user_id)

    def _get_sync(self, guild_id: int, user_id: int, name: str) -> list[PlaylistTrack]:
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT t.title, t.url, t.duration, t.thumbnail
                FROM music_playlist_tracks AS t
                JOIN music_playlists AS p ON p.id = t.playlist_id
                WHERE p.guild_id = ? AND p.user_id = ? AND p.name = ?
                ORDER BY t.position
                """,
                (guild_id, user_id, name),
            ).fetchall()
        return [
            PlaylistTrack(
                title=str(row["title"]),
                url=str(row["url"]),
                duration=int(row["duration"]) if row["duration"] is not None else None,
                thumbnail=str(row["thumbnail"]) if row["thumbnail"] else None,
            )
            for row in rows
        ]

    async def get(self, guild_id: int, user_id: int, name: str) -> list[PlaylistTrack]:
        return await asyncio.to_thread(self._get_sync, guild_id, user_id, name.strip())
