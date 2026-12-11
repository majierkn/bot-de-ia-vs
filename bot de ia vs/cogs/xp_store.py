"""Persistência de XP e níveis de música por servidor."""

from __future__ import annotations

import asyncio
import math
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

LEVEL_XP_BASE = 100
DEFAULT_DATABASE = Path(__file__).resolve().parent.parent / "data" / "music_xp.sqlite3"


@dataclass(frozen=True, slots=True)
class XPProfile:
    user_id: int
    xp: int
    level: int
    level_xp: int
    next_level_xp: int
    rank: int
    display_name: str = ""

    @property
    def progress_percent(self) -> int:
        if self.next_level_xp <= 0:
            return 100
        return min(100, round(self.level_xp / self.next_level_xp * 100))

    def to_dict(self) -> dict[str, int | str]:
        return {
            "userId": self.user_id,
            "displayName": self.display_name,
            "xp": self.xp,
            "level": self.level,
            "levelXp": self.level_xp,
            "nextLevelXp": self.next_level_xp,
            "progressPercent": self.progress_percent,
            "rank": self.rank,
        }


def xp_level(xp: int) -> tuple[int, int, int]:
    level = math.isqrt(max(0, xp) // LEVEL_XP_BASE)
    current_level_total = level**2 * LEVEL_XP_BASE
    next_level_total = (level + 1) ** 2 * LEVEL_XP_BASE
    return level, xp - current_level_total, next_level_total - current_level_total


class MusicXPStore:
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
                CREATE TABLE IF NOT EXISTS music_xp (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    xp INTEGER NOT NULL DEFAULT 0 CHECK (xp >= 0),
                    display_name TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (guild_id, user_id)
                )
                """
            )
            columns = {
                str(row["name"]) for row in connection.execute("PRAGMA table_info(music_xp)")
            }
            if "display_name" not in columns:
                connection.execute(
                    "ALTER TABLE music_xp ADD COLUMN display_name TEXT NOT NULL DEFAULT ''"
                )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS music_xp_leaderboard "
                "ON music_xp (guild_id, xp DESC, user_id ASC)"
            )

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize_sync)

    def _add_xp_sync(
        self,
        guild_id: int,
        user_id: int,
        amount: int,
        display_name: str,
    ) -> int:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """
                INSERT INTO music_xp (guild_id, user_id, xp, display_name)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (guild_id, user_id)
                DO UPDATE SET
                    xp = music_xp.xp + excluded.xp,
                    display_name = CASE
                        WHEN excluded.display_name <> '' THEN excluded.display_name
                        ELSE music_xp.display_name
                    END
                """,
                (guild_id, user_id, amount, display_name),
            )
            row = connection.execute(
                "SELECT xp FROM music_xp WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            ).fetchone()
        return int(row["xp"])

    async def add_xp(
        self,
        guild_id: int,
        user_id: int,
        amount: int,
        display_name: str = "",
    ) -> int:
        if amount <= 0:
            raise ValueError("amount precisa ser positivo")
        return await asyncio.to_thread(
            self._add_xp_sync,
            guild_id,
            user_id,
            amount,
            display_name.strip(),
        )

    def _profile_sync(self, guild_id: int, user_id: int) -> XPProfile:
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                "SELECT xp, display_name FROM music_xp WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            ).fetchone()
            xp = int(row["xp"]) if row is not None else 0
            rank_row = connection.execute(
                "SELECT COUNT(*) + 1 AS rank FROM music_xp "
                "WHERE guild_id = ? AND (xp > ? OR (xp = ? AND user_id < ?))",
                (guild_id, xp, xp, user_id),
            ).fetchone()
        level, level_xp, next_level_xp = xp_level(xp)
        return XPProfile(
            user_id=user_id,
            xp=xp,
            level=level,
            level_xp=level_xp,
            next_level_xp=next_level_xp,
            rank=int(rank_row["rank"]),
            display_name=str(row["display_name"]) if row is not None else "",
        )

    async def get_profile(self, guild_id: int, user_id: int) -> XPProfile:
        return await asyncio.to_thread(self._profile_sync, guild_id, user_id)

    def _leaderboard_sync(self, guild_id: int, limit: int) -> list[tuple[int, int, str]]:
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                "SELECT user_id, xp, display_name FROM music_xp WHERE guild_id = ? "
                "ORDER BY xp DESC, user_id ASC LIMIT ?",
                (guild_id, limit),
            ).fetchall()
        return [(int(row["user_id"]), int(row["xp"]), str(row["display_name"])) for row in rows]

    async def get_leaderboard(self, guild_id: int, limit: int = 10) -> list[tuple[int, XPProfile]]:
        rows = await asyncio.to_thread(self._leaderboard_sync, guild_id, limit)
        leaderboard = []
        for rank, (user_id, xp, display_name) in enumerate(rows, start=1):
            level, level_xp, next_level_xp = xp_level(xp)
            leaderboard.append(
                (
                    user_id,
                    XPProfile(
                        user_id=user_id,
                        xp=xp,
                        level=level,
                        level_xp=level_xp,
                        next_level_xp=next_level_xp,
                        rank=rank,
                        display_name=display_name,
                    ),
                )
            )
        return leaderboard
