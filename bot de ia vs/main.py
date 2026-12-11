"""Entrada do bot de música para Discord."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import discord
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("musicbot")
COMMAND_SYNC_STATE = Path("data/command_sync_state.json")


class MusicBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.voice_states = True
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            help_command=None,
            description="Bot de música com comandos de aplicativo.",
        )
        self.dashboard_server: Any | None = None
        self.dashboard_task: asyncio.Task[None] | None = None
        self.lavalink_service: Any | None = None
        self.started_at = time.time()

    async def setup_hook(self) -> None:
        await self.load_extension("cogs.music")
        if os.getenv("LAVALINK_ENABLED", "false").strip().lower() == "true":
            from cogs.lavalink_service import LavalinkService, LavalinkSettings

            self.lavalink_service = LavalinkService(self, LavalinkSettings.from_env())
            await self.lavalink_service.start()
            logger.info("Backend Lavalink ativado; conexão em segundo plano.")
        count, changed = await self.sync_application_commands()
        if changed:
            logger.info("Sincronizados %s comandos de aplicativo.", count)
        else:
            logger.info("Comandos de aplicativo inalterados; sync ignorado.")

        if os.getenv("WEB_ENABLED", "false").strip().lower() == "true":
            import uvicorn

            from dashboard import DashboardSettings, create_dashboard_app

            settings = DashboardSettings.from_env()
            server_config = uvicorn.Config(
                create_dashboard_app(self, settings),
                host=settings.host,
                port=settings.port,
                log_level="info",
                access_log=False,
            )
            self.dashboard_server = uvicorn.Server(server_config)
            self.dashboard_task = asyncio.create_task(
                self.dashboard_server.serve(),
                name="ritmo-dashboard",
            )
            logger.info("Painel iniciado em %s.", settings.base_url)

    async def sync_application_commands(self, *, force: bool = False) -> tuple[int, bool]:
        dev_guild_id = os.getenv("DEV_GUILD_ID", "").strip()
        guild = discord.Object(id=int(dev_guild_id)) if dev_guild_id else None
        if guild is not None:
            self.tree.copy_global_to(guild=guild)
            target = f"guild:{guild.id}"
            commands = self.tree.get_commands(guild=guild)
        else:
            target = "global"
            commands = self.tree.get_commands()

        serialized = [command.to_dict(tree=self.tree) for command in commands]
        fingerprint = hashlib.sha256(
            json.dumps(serialized, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        try:
            state = json.loads(COMMAND_SYNC_STATE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = {}
        if not force and state.get(target) == fingerprint:
            return 0, False

        synced = await self.tree.sync(guild=guild)
        state[target] = fingerprint
        COMMAND_SYNC_STATE.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = COMMAND_SYNC_STATE.with_suffix(".tmp")
        temporary_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        temporary_path.replace(COMMAND_SYNC_STATE)
        return len(synced), True

    async def close(self) -> None:
        if self.lavalink_service is not None:
            await self.lavalink_service.close()
        if self.dashboard_server is not None:
            self.dashboard_server.should_exit = True
            if self.dashboard_task is not None:
                try:
                    await asyncio.wait_for(self.dashboard_task, timeout=10)
                except (TimeoutError, asyncio.TimeoutError):
                    self.dashboard_task.cancel()
                    await asyncio.gather(self.dashboard_task, return_exceptions=True)
        await super().close()

    async def on_ready(self) -> None:
        if self.user is not None:
            await self.change_presence(
                activity=discord.Activity(
                    type=discord.ActivityType.listening,
                    name="/music play",
                )
            )
            logger.info("Conectado como %s (ID %s).", self.user, self.user.id)

    async def on_wavelink_node_ready(self, payload: Any) -> None:
        if self.lavalink_service is not None:
            await self.lavalink_service.node_ready(payload)

    async def on_wavelink_node_disconnected(self, payload: Any) -> None:
        if self.lavalink_service is not None:
            await self.lavalink_service.node_disconnected(payload.node)

    async def on_wavelink_node_closed(self, node: Any, disconnected: list[Any]) -> None:
        if self.lavalink_service is not None:
            await self.lavalink_service.node_closed(node, disconnected)


def main() -> None:
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit("Configure DISCORD_TOKEN no arquivo .env antes de iniciar o bot.")

    bot = MusicBot()
    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
