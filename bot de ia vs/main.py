"""Entrada do bot de música para Discord."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

LOG_FORMAT = "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
log_path = Path(os.getenv("RITMO_LOG_FILE", "logs/ritmo.log"))
log_path.parent.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format=LOG_FORMAT,
    handlers=[
        logging.StreamHandler(),
        RotatingFileHandler(log_path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"),
    ],
)
logger = logging.getLogger("musicbot")
COMMAND_SYNC_STATE = Path("data/command_sync_state.json")

ENGLISH_COMMAND_TEXT = {
    "Mostra os comandos de música disponíveis.": "Shows the available music commands.",
    "Busca uma música ou adiciona um link à fila.": "Searches for a song or adds a link to the queue.",
    "Entra no seu canal de voz.": "Joins your voice channel.",
    "Pausa a música atual.": "Pauses the current track.",
    "Retoma a música pausada.": "Resumes the paused track.",
    "Pula para a próxima música.": "Skips to the next track.",
    "Interrompe a música e limpa a fila.": "Stops playback and clears the queue.",
    "Limpa a fila e sai do canal de voz.": "Clears the queue and leaves voice chat.",
    "Mostra as próximas músicas da fila.": "Shows upcoming tracks in the queue.",
    "Exibe a música atual e os controles.": "Shows the current track and playback controls.",
    "Mostra o estado do player neste servidor.": "Shows the player status for this server.",
    "Ajusta o volume entre 5% e 100%.": "Sets the volume from 5% to 100%.",
    "Embaralha as músicas que ainda não tocaram.": "Shuffles the tracks that have not played yet.",
    "Remove uma posição da fila.": "Removes a position from the queue.",
    "Remove todas as músicas que ainda não tocaram.": "Removes every track that has not played yet.",
    "Salva a fila atual como uma playlist.": "Saves the current queue as a playlist.",
    "Lista suas playlists salvas neste servidor.": "Lists your saved playlists on this server.",
    "Carrega uma playlist na fila.": "Loads a playlist into the queue.",
    "Adiciona ou remove a faixa atual dos favoritos.": "Adds or removes the current track from favorites.",
    "Mostra seu nível e XP de música no servidor.": "Shows your music level and XP on this server.",
    "Mostra o ranking de XP de música do servidor.": "Shows the server music XP leaderboard.",
    "Busca uma música e adiciona à fila.": "Searches for a song and adds it to the queue.",
    "Gerencie a fila": "Manage the queue",
    "Gerencie suas playlists": "Manage your playlists",
    "Configurações administrativas do servidor": "Server administration settings",
    "Exibe as configurações deste servidor.": "Shows this server's settings.",
    "Altera uma configuração permitida do servidor.": "Changes a configurable server setting.",
    "Nome da música ou link de uma fonte compatível": "Song name or link from a supported source",
    "Nome exato da playlist": "Exact playlist name",
    "Selecione um favorito para removê-lo": "Select a favorite to remove it",
    "Página da fila": "Queue page",
}


class RitmoTranslator(app_commands.Translator):
    async def translate(
        self,
        string: app_commands.locale_str,
        locale: discord.Locale,
        _context: app_commands.TranslationContext,
    ) -> str | None:
        if locale is discord.Locale.american_english:
            return ENGLISH_COMMAND_TEXT.get(str(string))
        return None


class RitmoCommandTree(app_commands.CommandTree):
    async def on_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        error_id = secrets.token_hex(4)
        logger.error(
            "Erro de comando de aplicativo [%s]",
            error_id,
            exc_info=(type(error), error, error.__traceback__),
        )
        if isinstance(error, app_commands.CommandOnCooldown):
            message = f"Aguarde {error.retry_after:.1f}s antes de tentar novamente."
        elif isinstance(error, app_commands.MissingPermissions):
            message = "Você não tem permissão para usar este comando."
        elif isinstance(error, app_commands.CheckFailure):
            message = "Você não tem permissão para usar este comando."
        else:
            message = f"O comando falhou. Informe este código ao suporte: `{error_id}`."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            logger.info("A interação expirou antes da resposta [%s].", error_id)


class MusicBot(commands.Bot):
    def __init__(self) -> None:
        token = os.getenv("DISCORD_TOKEN", "").strip()
        if not token or token == "cole_o_token_do_bot_aqui":
            raise RuntimeError("DISCORD_TOKEN não foi definido. Configure o token no arquivo .env.")
        for key, default, minimum, maximum in (
            ("WEB_PORT", "8080", 1, 65535),
        ):
            raw_value = os.getenv(key, default).strip()
            try:
                number = int(raw_value)
            except ValueError as error:
                raise RuntimeError(f"{key} deve ser um número entre {minimum} e {maximum}.") from error
            if not minimum <= number <= maximum:
                raise RuntimeError(f"{key} deve ser um número entre {minimum} e {maximum}.")
        if os.getenv("WEB_ENABLED", "false").strip().lower() == "true":
            required = ("DISCORD_CLIENT_ID", "DISCORD_CLIENT_SECRET", "WEB_SESSION_SECRET")
            missing = [key for key in required if not os.getenv(key, "").strip()]
            if missing:
                raise RuntimeError(f"Painel habilitado sem configuração: {', '.join(missing)}.")
        if os.getenv("LAVALINK_ENABLED", "false").strip().lower() == "true":
            required = ("LAVALINK_URI", "LAVALINK_PASSWORD")
            missing = [key for key in required if not os.getenv(key, "").strip()]
            if missing:
                raise RuntimeError(f"Lavalink habilitado sem configuração: {', '.join(missing)}.")
        intents = discord.Intents.none()
        intents.guilds = True
        intents.voice_states = True
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            help_command=None,
            description="Bot de música com comandos de aplicativo.",
            tree_cls=RitmoCommandTree,
        )
        self.dashboard_server: Any | None = None
        self.dashboard_task: asyncio.Task[None] | None = None
        self.lavalink_service: Any | None = None
        self.started_at = time.time()

    async def setup_hook(self) -> None:
        await self.load_extension("cogs.music")
        await self.tree.set_translator(RitmoTranslator())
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
