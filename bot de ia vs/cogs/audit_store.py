"""Auditoria das alterações administrativas do Ritmo."""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from cogs.xp_store import DEFAULT_DATABASE


@dataclass(frozen=True, slots=True)
class AuditEvent:
    id: int
    guild_id: int
    user_id: int
    action: str
    changes: dict[str, object]
    created_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "guildId": self.guild_id,
            "userId": self.user_id,
            "action": self.action,
            "changes": self.changes,
            "createdAt": self.created_at,
        }


class AuditLogStore:
    def __init__(self, database_path: Path | str = DEFAULT_DATABASE) -> None:
        self.database_path = Path(database_path)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=10000")
        return connection

    def _initialize_sync(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    changes_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_events_guild ON audit_events(guild_id, id DESC)"
            )

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize_sync)

    def _record_sync(
        self, guild_id: int, user_id: int, action: str, changes_json: str
    ) -> AuditEvent:
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO audit_events (guild_id, user_id, action, changes_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (guild_id, user_id, action, changes_json, created_at),
            )
            return AuditEvent(cursor.lastrowid or 0, guild_id, user_id, action, {}, created_at)

    async def record(
        self, guild_id: int, user_id: int, action: str, changes: dict[str, object]
    ) -> AuditEvent:
        import json

        event = await asyncio.to_thread(
            self._record_sync, guild_id, user_id, action, json.dumps(changes, ensure_ascii=False)
        )
        return AuditEvent(
            event.id, event.guild_id, event.user_id, event.action, changes, event.created_at
        )

    def _list_sync(self, guild_id: int, limit: int) -> list[AuditEvent]:
        import json

        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM audit_events WHERE guild_id = ? ORDER BY id DESC LIMIT ?",
                (guild_id, limit),
            ).fetchall()
        return [
            AuditEvent(
                int(row["id"]),
                int(row["guild_id"]),
                int(row["user_id"]),
                str(row["action"]),
                json.loads(row["changes_json"]),
                str(row["created_at"]),
            )
            for row in rows
        ]

    async def list(self, guild_id: int, limit: int = 50) -> list[AuditEvent]:
        return await asyncio.to_thread(self._list_sync, guild_id, max(1, min(limit, 100)))
