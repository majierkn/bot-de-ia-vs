"""Persistência das preferências administrativas de cada servidor."""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any, cast

from cogs.xp_store import DEFAULT_DATABASE


@dataclass(frozen=True, slots=True)
class GuildSettings:
    guild_id: int
    command_channel_id: int | None = None
    voice_channel_id: int | None = None
    dj_role_id: int | None = None
    admin_role_ids: tuple[int, ...] = ()
    default_volume: int = 50
    autoplay_mode: str = "disabled"
    loop_mode: str = "off"
    locale: str = "pt-BR"
    xp_enabled: bool = True
    ranking_enabled: bool = True
    logs_enabled: bool = False
    log_channel_id: int | None = None
    queue_limit: int = 100
    panel_enabled: bool = True
    always_on: bool = False
    plan: str = "free"

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


class GuildSettingsStore:
    """Store isolado para facilitar uma futura migração para PostgreSQL."""

    def __init__(self, database_path: Path | str = DEFAULT_DATABASE) -> None:
        self.database_path = Path(database_path)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=10000")
        return connection

    @staticmethod
    def _create_table(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS guild_settings (
                guild_id INTEGER PRIMARY KEY,
                command_channel_id INTEGER,
                voice_channel_id INTEGER,
                dj_role_id INTEGER,
                admin_role_ids TEXT NOT NULL DEFAULT '',
                default_volume INTEGER NOT NULL DEFAULT 50,
                autoplay_mode TEXT NOT NULL DEFAULT 'disabled',
                loop_mode TEXT NOT NULL DEFAULT 'off',
                locale TEXT NOT NULL DEFAULT 'pt-BR',
                xp_enabled INTEGER NOT NULL DEFAULT 1,
                ranking_enabled INTEGER NOT NULL DEFAULT 1,
                logs_enabled INTEGER NOT NULL DEFAULT 0,
                log_channel_id INTEGER,
                queue_limit INTEGER NOT NULL DEFAULT 100,
                panel_enabled INTEGER NOT NULL DEFAULT 1,
                always_on INTEGER NOT NULL DEFAULT 0,
                plan TEXT NOT NULL DEFAULT 'free'
            )
            """
        )

    def _initialize_sync(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            self._create_table(connection)

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize_sync)

    @staticmethod
    def _from_row(row: sqlite3.Row) -> GuildSettings:
        role_text = str(row["admin_role_ids"] or "")
        roles = tuple(int(value) for value in role_text.split(",") if value)
        return GuildSettings(
            guild_id=int(row["guild_id"]),
            command_channel_id=cast(int | None, row["command_channel_id"]),
            voice_channel_id=cast(int | None, row["voice_channel_id"]),
            dj_role_id=cast(int | None, row["dj_role_id"]),
            admin_role_ids=roles,
            default_volume=int(row["default_volume"]),
            autoplay_mode=str(row["autoplay_mode"]),
            loop_mode=str(row["loop_mode"]),
            locale=str(row["locale"]),
            xp_enabled=bool(row["xp_enabled"]),
            ranking_enabled=bool(row["ranking_enabled"]),
            logs_enabled=bool(row["logs_enabled"]),
            log_channel_id=cast(int | None, row["log_channel_id"]),
            queue_limit=int(row["queue_limit"]),
            panel_enabled=bool(row["panel_enabled"]),
            always_on=bool(row["always_on"]),
            plan=str(row["plan"]),
        )

    def _get_sync(self, guild_id: int) -> GuildSettings:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO guild_settings (guild_id) VALUES (?) ON CONFLICT(guild_id) DO NOTHING",
                (guild_id,),
            )
            row = connection.execute(
                "SELECT * FROM guild_settings WHERE guild_id = ?", (guild_id,)
            ).fetchone()
            if row is not None:
                return self._from_row(row)
            raise RuntimeError("Não foi possível carregar as configurações do servidor.")

    async def get(self, guild_id: int) -> GuildSettings:
        return await asyncio.to_thread(self._get_sync, guild_id)

    def _save_sync(self, settings: GuildSettings) -> None:
        roles = ",".join(str(value) for value in settings.admin_role_ids)
        with self._connect() as connection:
            self._write_settings(connection, settings, roles)

    @staticmethod
    def _write_settings(
        connection: sqlite3.Connection, settings: GuildSettings, roles: str | None = None
    ) -> None:
        role_text = roles if roles is not None else ",".join(map(str, settings.admin_role_ids))
        connection.execute(
                """
                INSERT INTO guild_settings (
                    guild_id, command_channel_id, voice_channel_id, dj_role_id,
                    admin_role_ids, default_volume, autoplay_mode, loop_mode,
                    locale, xp_enabled, ranking_enabled, logs_enabled, log_channel_id,
                    queue_limit, panel_enabled, always_on, plan
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET
                    command_channel_id=excluded.command_channel_id,
                    voice_channel_id=excluded.voice_channel_id,
                    dj_role_id=excluded.dj_role_id,
                    admin_role_ids=excluded.admin_role_ids,
                    default_volume=excluded.default_volume,
                    autoplay_mode=excluded.autoplay_mode,
                    loop_mode=excluded.loop_mode,
                    locale=excluded.locale,
                    xp_enabled=excluded.xp_enabled,
                    ranking_enabled=excluded.ranking_enabled,
                    logs_enabled=excluded.logs_enabled,
                    log_channel_id=excluded.log_channel_id,
                    queue_limit=excluded.queue_limit,
                    panel_enabled=excluded.panel_enabled,
                    always_on=excluded.always_on,
                    plan=excluded.plan
                """,
                (
                    settings.guild_id,
                    settings.command_channel_id,
                    settings.voice_channel_id,
                    settings.dj_role_id,
                    role_text,
                    settings.default_volume,
                    settings.autoplay_mode,
                    settings.loop_mode,
                    settings.locale,
                    int(settings.xp_enabled),
                    int(settings.ranking_enabled),
                    int(settings.logs_enabled),
                    settings.log_channel_id,
                    settings.queue_limit,
                    int(settings.panel_enabled),
                    int(settings.always_on),
                    settings.plan,
                ),
            )

    def _update_sync(
        self, guild_id: int, changes: dict[str, Any]
    ) -> tuple[GuildSettings, GuildSettings]:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO guild_settings (guild_id) VALUES (?) ON CONFLICT(guild_id) DO NOTHING",
                (guild_id,),
            )
            row = connection.execute(
                "SELECT * FROM guild_settings WHERE guild_id = ?", (guild_id,)
            ).fetchone()
            if row is None:
                raise RuntimeError("Não foi possível carregar as configurações do servidor.")
            current = self._from_row(row)
            updated = replace(current, **changes)
            self._write_settings(connection, updated)
            return current, updated

    async def save(self, settings: GuildSettings) -> None:
        await asyncio.to_thread(self._save_sync, settings)

    async def update(
        self, guild_id: int, changes: dict[str, Any]
    ) -> tuple[GuildSettings, GuildSettings]:
        allowed = {field.name for field in fields(GuildSettings) if field.name != "guild_id"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"Configurações desconhecidas: {', '.join(sorted(unknown))}")
        normalized = dict(changes)
        if "admin_role_ids" in normalized:
            normalized["admin_role_ids"] = tuple(
                int(value) for value in normalized["admin_role_ids"]
            )
        return await asyncio.to_thread(self._update_sync, guild_id, normalized)

    async def reset(self, guild_id: int) -> tuple[GuildSettings, GuildSettings]:
        return await asyncio.to_thread(self._reset_sync, guild_id)

    def _reset_sync(self, guild_id: int) -> tuple[GuildSettings, GuildSettings]:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO guild_settings (guild_id) VALUES (?) ON CONFLICT(guild_id) DO NOTHING",
                (guild_id,),
            )
            row = connection.execute(
                "SELECT * FROM guild_settings WHERE guild_id = ?", (guild_id,)
            ).fetchone()
            if row is None:
                raise RuntimeError("Não foi possível carregar as configurações do servidor.")
            current = self._from_row(row)
            updated = GuildSettings(guild_id=guild_id)
            self._write_settings(connection, updated)
            return current, updated
