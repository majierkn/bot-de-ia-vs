"""Painel web autenticado para controlar os players do bot."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast
from urllib.parse import urlsplit

import discord
import httpx
import wavelink
from discord.ext import commands
from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.base import RequestResponseEndpoint
from starlette.middleware.sessions import SessionMiddleware

from cogs.audit_store import AuditEvent, AuditLogStore
from cogs.guild_settings_store import GuildSettings
from cogs.music import GuildPlayer, Music, MusicError, Track
from cogs.xp_store import DEFAULT_DATABASE

logger = logging.getLogger(__name__)
WEB_DIRECTORY = Path(__file__).parent / "web"
DISCORD_API = "https://discord.com/api/v10"
DISCORD_OAUTH = "https://discord.com/api/oauth2"
DISCORD_AUTHORIZE = "https://discord.com/oauth2/authorize"
SESSION_LIFETIME_SECONDS = 3600
ALLOW_MANAGE_GUILD_ADMIN = False
GUILD_ACCESS_CACHE_SECONDS = 45
WEBSOCKET_ACCESS_RECHECK_SECONDS = 30
WEBSOCKET_MAX_PER_GUILD = 8
WEBSOCKET_MAX_PER_USER = 3
PLAY_REQUESTS_PER_MINUTE = 5
PLAY_RATE_WINDOW_SECONDS = 60
MUTATIONS_PER_MINUTE = 30


@dataclass(frozen=True, slots=True)
class DashboardSettings:
    client_id: str
    client_secret: str
    session_secret: str
    base_url: str
    host: str
    port: int

    @property
    def origin(self) -> str:
        parsed = urlsplit(self.base_url)
        return f"{parsed.scheme}://{parsed.netloc}"

    @property
    def redirect_uri(self) -> str:
        return f"{self.base_url}/auth/discord/callback"

    @property
    def secure_cookie(self) -> bool:
        return urlsplit(self.base_url).scheme == "https"

    @classmethod
    def from_env(cls) -> DashboardSettings:
        client_id = os.getenv("DISCORD_CLIENT_ID", "").strip()
        client_secret = os.getenv("DISCORD_CLIENT_SECRET", "").strip()
        session_secret = os.getenv("WEB_SESSION_SECRET", "").strip()
        base_url = os.getenv("WEB_BASE_URL", "http://127.0.0.1:8080").strip().rstrip("/")
        host = os.getenv("WEB_HOST", "127.0.0.1").strip()
        try:
            port = int(os.getenv("WEB_PORT", "8080"))
        except ValueError as error:
            raise RuntimeError("WEB_PORT precisa ser um número entre 1 e 65535.") from error

        missing = [
            name
            for name, value in (
                ("DISCORD_CLIENT_ID", client_id),
                ("DISCORD_CLIENT_SECRET", client_secret),
                ("WEB_SESSION_SECRET", session_secret),
            )
            if not value
        ]
        if missing:
            raise RuntimeError(
                "Configure estas variáveis para ativar o painel: " + ", ".join(missing)
            )
        if len(session_secret) < 32:
            raise RuntimeError("WEB_SESSION_SECRET precisa ter pelo menos 32 caracteres.")
        if not client_id.isdecimal():
            raise RuntimeError("DISCORD_CLIENT_ID precisa ser o Application ID numérico.")

        parsed_url = urlsplit(base_url)
        if (
            parsed_url.scheme not in {"http", "https"}
            or not parsed_url.netloc
            or parsed_url.path not in {"", "/"}
        ):
            raise RuntimeError("WEB_BASE_URL precisa ser uma origem HTTP(S), sem caminho.")
        if parsed_url.scheme != "https" and parsed_url.hostname not in {
            "localhost",
            "127.0.0.1",
        }:
            raise RuntimeError("Use HTTPS em WEB_BASE_URL fora do computador local.")
        if not 1 <= port <= 65535:
            raise RuntimeError("WEB_PORT precisa estar entre 1 e 65535.")

        return cls(
            client_id=client_id,
            client_secret=client_secret,
            session_secret=session_secret,
            base_url=base_url,
            host=host,
            port=port,
        )


@dataclass(slots=True)
class DashboardSession:
    user_id: int
    username: str
    display_name: str
    avatar_url: str | None
    csrf_token: str
    guilds: dict[int, str]
    expires_at: float


class DashboardSessionStore:
    def __init__(self, database_path: Path = DEFAULT_DATABASE) -> None:
        self.database_path = database_path

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _create_table(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS dashboard_sessions (
                session_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                display_name TEXT NOT NULL,
                avatar_url TEXT,
                csrf_token TEXT NOT NULL,
                guilds_json TEXT NOT NULL,
                expires_at REAL NOT NULL
            )
            """
        )

    def _load_sync(self) -> dict[str, DashboardSession]:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.execute("PRAGMA journal_mode=WAL")
            self._create_table(connection)
            connection.execute(
                "DELETE FROM dashboard_sessions WHERE expires_at <= ?",
                (time.time(),),
            )
            rows = connection.execute("SELECT * FROM dashboard_sessions").fetchall()
        return {
            str(row["session_id"]): DashboardSession(
                user_id=int(row["user_id"]),
                username=str(row["username"]),
                display_name=str(row["display_name"]),
                avatar_url=row["avatar_url"],
                csrf_token=str(row["csrf_token"]),
                guilds={
                    int(guild_id): str(name)
                    for guild_id, name in json.loads(row["guilds_json"]).items()
                },
                expires_at=float(row["expires_at"]),
            )
            for row in rows
        }

    async def load(self) -> dict[str, DashboardSession]:
        return await asyncio.to_thread(self._load_sync)

    def _save_sync(self, session_id: str, session: DashboardSession) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            self._create_table(connection)
            connection.execute(
                """
                INSERT INTO dashboard_sessions (
                    session_id, user_id, username, display_name, avatar_url,
                    csrf_token, guilds_json, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (session_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    username = excluded.username,
                    display_name = excluded.display_name,
                    avatar_url = excluded.avatar_url,
                    csrf_token = excluded.csrf_token,
                    guilds_json = excluded.guilds_json,
                    expires_at = excluded.expires_at
                """,
                (
                    session_id,
                    session.user_id,
                    session.username,
                    session.display_name,
                    session.avatar_url,
                    session.csrf_token,
                    json.dumps(session.guilds),
                    session.expires_at,
                ),
            )

    async def save(self, session_id: str, session: DashboardSession) -> None:
        await asyncio.to_thread(self._save_sync, session_id, session)

    def _delete_sync(self, session_id: str) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "DELETE FROM dashboard_sessions WHERE session_id = ?",
                (session_id,),
            )

    async def delete(self, session_id: str) -> None:
        await asyncio.to_thread(self._delete_sync, session_id)

    def _get_sync(self, session_id: str) -> DashboardSession | None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            self._create_table(connection)
            row = connection.execute(
                "SELECT * FROM dashboard_sessions WHERE session_id = ? AND expires_at > ?",
                (session_id, time.time()),
            ).fetchone()
        if row is None:
            return None
        return DashboardSession(
            user_id=int(row["user_id"]),
            username=str(row["username"]),
            display_name=str(row["display_name"]),
            avatar_url=row["avatar_url"],
            csrf_token=str(row["csrf_token"]),
            guilds={
                int(guild_id): str(name)
                for guild_id, name in json.loads(row["guilds_json"]).items()
            },
            expires_at=float(row["expires_at"]),
        )

    async def get(self, session_id: str) -> DashboardSession | None:
        return await asyncio.to_thread(self._get_sync, session_id)

    def _delete_expired_sync(self, now: float) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "DELETE FROM dashboard_sessions WHERE expires_at <= ?",
                (now,),
            )

    async def delete_expired(self, now: float) -> None:
        await asyncio.to_thread(self._delete_expired_sync, now)


@dataclass(frozen=True, slots=True)
class DashboardRequester:
    id: int
    display_name: str


class PlayRequest(BaseModel):
    query: str = Field(min_length=1, max_length=300)


class ControlRequest(BaseModel):
    action: Literal[
        "pause",
        "resume",
        "skip",
        "stop",
        "leave",
        "shuffle",
        "clear",
        "remove",
        "remove_many",
        "move",
        "jump",
        "loop",
        "filter",
        "autoplay",
        "seek",
    ]
    position: int | None = Field(default=None, ge=1, le=100)
    destination: int | None = Field(default=None, ge=1, le=100)
    positions: list[int] | None = Field(default=None, min_length=1, max_length=100)
    position_seconds: int | None = Field(default=None, ge=0, le=86400)
    loop_mode: Literal["off", "track", "queue"] | None = None
    filter_mode: Literal["off", "nightcore", "vaporwave", "bassboost", "karaoke"] | None = None
    autoplay_mode: Literal["disabled", "partial", "enabled"] | None = None


class VolumeRequest(BaseModel):
    level: int = Field(ge=5, le=100)


class GuildSettingsPatch(BaseModel):
    command_channel_id: int | None = Field(default=None, ge=1)
    voice_channel_id: int | None = Field(default=None, ge=1)
    dj_role_id: int | None = Field(default=None, ge=1)
    admin_role_ids: list[int] | None = Field(default=None, max_length=10)
    default_volume: int | None = Field(default=None, ge=5, le=100)
    autoplay_mode: Literal["disabled", "partial", "enabled"] | None = None
    loop_mode: Literal["off", "track", "queue"] | None = None
    locale: Literal["pt-BR", "en-US"] | None = None
    xp_enabled: bool | None = None
    ranking_enabled: bool | None = None
    logs_enabled: bool | None = None
    log_channel_id: int | None = Field(default=None, ge=1)
    queue_limit: int | None = Field(default=None, ge=1, le=100)
    panel_enabled: bool | None = None
    always_on: bool | None = None


def _avatar_url(user_id: str, avatar: str | None) -> str | None:
    if not avatar:
        return None
    extension = "gif" if avatar.startswith("a_") else "png"
    return f"https://cdn.discordapp.com/avatars/{user_id}/{avatar}.{extension}?size=96"


async def _member_display_name(
    guild: discord.Guild,
    user_id: int,
    stored_name: str,
) -> str:
    if stored_name:
        return stored_name
    cached_member = guild.get_member(user_id)
    if cached_member is not None:
        return cached_member.display_name
    try:
        return (await guild.fetch_member(user_id)).display_name
    except discord.HTTPException:
        return f"Usuário {user_id}"


def create_dashboard_app(bot: commands.Bot, settings: DashboardSettings) -> FastAPI:
    session_store = DashboardSessionStore()
    active_streams: dict[tuple[int, int], int] = {}
    active_streams_lock = asyncio.Lock()
    audit_store = AuditLogStore()
    access_cache: dict[tuple[int, int], tuple[str, float]] = {}
    request_limits: dict[tuple[str, int], deque[float]] = defaultdict(deque)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await session_store.load()
        await audit_store.initialize()
        music = bot.get_cog("Music")
        if isinstance(music, Music):
            await music.guild_settings_store.initialize()
        yield

    app = FastAPI(title="Ritmo Dashboard", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret,
        session_cookie="ritmo_panel",
        max_age=SESSION_LIFETIME_SECONDS,
        same_site="lax",
        https_only=settings.secure_cookie,
    )

    async def _session(request: Request | WebSocket) -> DashboardSession:
        session_id = request.session.get("sid")
        current = await session_store.get(session_id) if isinstance(session_id, str) else None
        if current is None:
            request.session.clear()
            raise HTTPException(status_code=401, detail="Entre com sua conta Discord.")
        return current

    def _check_csrf(
        request: Request,
        current: DashboardSession,
        csrf_token: str | None,
    ) -> None:
        if request.headers.get("origin") != settings.origin:
            raise HTTPException(status_code=403, detail="Origem da solicitação não permitida.")
        if not csrf_token or not hmac.compare_digest(csrf_token, current.csrf_token):
            raise HTTPException(status_code=403, detail="Token de segurança inválido.")

    async def _authorized_guild(
        request: Request,
        guild_id: int,
        *,
        require_admin: bool = False,
    ) -> tuple[DashboardSession, discord.Guild]:
        current = await _session(request)
        guild = bot.get_guild(guild_id)
        if guild is None:
            raise HTTPException(status_code=404, detail="O bot não está neste servidor.")
        access = await _resolve_request_access(request, guild, current)
        if access == "none":
            raise HTTPException(status_code=403, detail="Você não pertence a este servidor.")
        if require_admin and access != "admin":
            raise HTTPException(
                status_code=403,
                detail="Apenas administradores podem acessar as configurações.",
            )
        return current, guild

    def _music_cog() -> Music:
        cog = bot.get_cog("Music")
        if cog is None:
            raise HTTPException(status_code=503, detail="O player de música ainda não está pronto.")
        return cast(Music, cog)

    async def _member_for_session(
        guild: discord.Guild,
        current: DashboardSession,
    ) -> discord.Member | None:
        member = guild.get_member(current.user_id)
        if member is not None:
            return member
        try:
            return await guild.fetch_member(current.user_id)
        except discord.HTTPException:
            return None

    async def resolve_access(
        guild: discord.Guild,
        current: DashboardSession,
        *,
        force: bool = False,
    ) -> str:
        """Resolve o acesso atual pelo membro e cargos reais no servidor."""
        now = time.monotonic()
        key = (guild.id, current.user_id)
        cached = access_cache.get(key)
        if not force and cached is not None and now - cached[1] < GUILD_ACCESS_CACHE_SECONDS:
            return cached[0]

        member = await _member_for_session(guild, current)
        if member is None:
            level = "none"
        elif (
            member.id == guild.owner_id
            or member.guild_permissions.administrator
            or (ALLOW_MANAGE_GUILD_ADMIN and member.guild_permissions.manage_guild)
        ):
            level = "admin"
        else:
            music = bot.get_cog("Music")
            if music is None:
                admin_role_ids: tuple[int, ...] = ()
            else:
                configured = await cast(Music, music).guild_settings_store.get(guild.id)
                admin_role_ids = configured.admin_role_ids
            member_role_ids = {role.id for role in member.roles}
            level = "admin" if member_role_ids.intersection(admin_role_ids) else "member"

        access_cache[key] = (level, now)
        return level

    async def _resolve_request_access(
        request: Request | WebSocket,
        guild: discord.Guild,
        current: DashboardSession,
        *,
        force: bool = False,
    ) -> str:
        access = await resolve_access(guild, current, force=force)
        state_cache = getattr(request.state, "guild_access", None)
        if state_cache is None:
            state_cache = {}
            request.state.guild_access = state_cache
        state_cache[guild.id] = access
        return access

    def _settings_payload(settings_value: GuildSettings) -> dict[str, object]:
        payload = settings_value.to_dict()
        payload["admin_role_ids"] = list(settings_value.admin_role_ids)
        return payload

    async def _publish_audit_event(
        guild: discord.Guild,
        settings_value: GuildSettings,
        event: AuditEvent,
    ) -> None:
        if not settings_value.logs_enabled or settings_value.log_channel_id is None:
            return
        channel = guild.get_channel(settings_value.log_channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        changed_fields = ", ".join(event.changes.keys()) or "configurações gerais"
        embed = discord.Embed(
            title="Auditoria do Ritmo",
            description=f"A ação **{event.action}** foi registrada no painel.",
            color=discord.Color.from_rgb(217, 244, 91),
            timestamp=discord.utils.parse_time(event.created_at),
        )
        embed.add_field(name="Administrador", value=f"<@{event.user_id}>", inline=True)
        embed.add_field(name="Campos alterados", value=changed_fields[:1024], inline=True)
        embed.set_footer(text="Ritmo · registro administrativo")
        try:
            await channel.send(embed=embed)
        except (discord.Forbidden, discord.HTTPException):
            logger.warning("Não foi possível publicar auditoria no canal %s.", channel.id)

    def _player_payload(guild: discord.Guild, music: Music) -> dict[str, object]:
        player = music.players.get(guild.id)
        if player is None or player.closed or not player.is_connected():
            return {
                "connected": False,
                "state": "idle",
                "channel": None,
                "current": None,
                "queue": [],
                "volume": 50,
                "loopMode": "off",
                "autoplayMode": "disabled",
                "position": None,
            }

        if player.is_playing():
            state = "playing"
        elif player.is_paused():
            state = "paused"
        else:
            state = "idle"

        def track_data(track: Track | None) -> dict[str, object] | None:
            if track is None:
                return None
            return {
                "title": track.title,
                "url": track.webpage_url,
                "duration": track.duration,
                "requester": track.requester,
                "thumbnail": track.thumbnail,
            }

        return {
            "connected": True,
            "state": state,
            "channel": player.voice.channel.name,
            "current": track_data(player.current),
            "queue": [track_data(track) for track in player.queue],
            "volume": round(player.volume * 100),
            "loopMode": player.loop_mode,
            "autoplayMode": player.autoplay_mode,
            "position": (
                round(player.voice.position / 1000)
                if player.uses_lavalink and player.current is not None
                else None
            ),
        }

    def _voice_channel(
        guild: discord.Guild,
        current: DashboardSession,
        music: Music,
        player: GuildPlayer | None,
    ) -> discord.VoiceChannel:
        channel = music.get_member_voice_channel(guild, current.user_id)
        if not isinstance(channel, discord.VoiceChannel):
            raise HTTPException(status_code=403, detail="Entre em um canal de voz primeiro.")
        if player is not None and player.voice.channel.id != channel.id:
            raise HTTPException(
                status_code=403,
                detail="Entre no mesmo canal de voz que o bot para controlar a reprodução.",
            )
        return channel

    def _limit_requests(user_id: int, scope: str, limit: int) -> None:
        now = time.monotonic()
        history = request_limits[(scope, user_id)]
        while history and now - history[0] >= PLAY_RATE_WINDOW_SECONDS:
            history.popleft()
        if len(history) >= limit:
            retry_after = max(1, int(PLAY_RATE_WINDOW_SECONDS - (now - history[0])))
            raise HTTPException(
                status_code=429,
                detail="Muitas solicitações em sequência. Aguarde antes de tentar novamente.",
                headers={"Retry-After": str(retry_after)},
            )
        history.append(now)

    @app.middleware("http")
    async def add_security_headers(
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data: https://cdn.discordapp.com https://images.unsplash.com "
            "https://i.ytimg.com https://yt3.ggpht.com https://i1.sndcdn.com; "
            "connect-src 'self'; base-uri 'self'; form-action 'self' https://discord.com; "
            "frame-ancestors 'none'; object-src 'none'",
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        if settings.secure_cookie:
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response

    @app.get("/config.js", include_in_schema=False)
    async def public_config() -> Response:
        source = (
            "window.RITMO_CONFIG = {"
            f"clientId: {json.dumps(settings.client_id)}, "
            f"panelUrl: {json.dumps(settings.base_url + '/panel')}"
            "};"
        )
        return Response(
            source,
            media_type="application/javascript",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/panel", include_in_schema=False)
    async def panel_page() -> FileResponse:
        return FileResponse(WEB_DIRECTORY / "panel.html")

    @app.get("/player", include_in_schema=False)
    async def player_page() -> FileResponse:
        return FileResponse(WEB_DIRECTORY / "panel.html")

    @app.get("/status", include_in_schema=False)
    async def status_page() -> FileResponse:
        return FileResponse(WEB_DIRECTORY / "status.html")

    @app.get("/docs", include_in_schema=False)
    async def docs_page() -> FileResponse:
        return FileResponse(WEB_DIRECTORY / "docs.html")

    @app.get("/features", include_in_schema=False)
    async def features_page() -> FileResponse:
        return FileResponse(WEB_DIRECTORY / "features.html")

    @app.get("/commands", include_in_schema=False)
    async def commands_page() -> FileResponse:
        return FileResponse(WEB_DIRECTORY / "commands.html")

    @app.get("/privacy", include_in_schema=False)
    async def privacy_page() -> FileResponse:
        return FileResponse(WEB_DIRECTORY / "privacy.html")

    @app.get("/terms", include_in_schema=False)
    async def terms_page() -> FileResponse:
        return FileResponse(WEB_DIRECTORY / "terms.html")

    @app.get("/api/status")
    async def public_status() -> dict[str, object]:
        music = cast(Music | None, bot.get_cog("Music"))
        lavalink = getattr(bot, "lavalink_service", None)
        lavalink_enabled = lavalink is not None
        lavalink_connected = bool(lavalink_enabled and lavalink.connected)
        latency_ms = round(bot.latency * 1000) if bot.latency != float("inf") else None
        queued_tracks = sum(len(player.queue) for player in music.players.values()) if music else 0
        return {
            "ok": bool(bot.is_ready() and (not lavalink_enabled or lavalink_connected)),
            "ready": bot.is_ready(),
            "guilds": len(bot.guilds),
            "activePlayers": len(music.players) if music is not None else 0,
            "queuedTracks": queued_tracks,
            "playbackErrors": getattr(music, "playback_errors", 0),
            "lavalink": lavalink_connected,
            "lavalinkEnabled": lavalink_enabled,
            "lavalinkConnectionAttempts": getattr(lavalink, "connection_attempts", 0),
            "lavalinkReconnections": getattr(lavalink, "reconnections", 0),
            "lavalinkResumed": getattr(lavalink, "last_session_resumed", None),
            "audioBackend": "lavalink" if lavalink_connected else "ffmpeg",
            "latencyMs": latency_ms,
            "uptimeSeconds": max(0, round(time.time() - getattr(bot, "started_at", time.time()))),
        }

    @app.get("/healthz", include_in_schema=False)
    async def health_check() -> dict[str, object]:
        status = await public_status()
        if not status["ok"]:
            raise HTTPException(status_code=503, detail=status)
        return {"status": "ok", **status}

    @app.get("/metrics", include_in_schema=False, response_class=PlainTextResponse)
    async def metrics() -> str:
        status = await public_status()
        ready = 1 if status["ready"] else 0
        lavalink = 1 if status["lavalink"] else 0
        return "\n".join(
            [
                "# HELP ritmo_ready Whether the Discord bot is ready.",
                "# TYPE ritmo_ready gauge",
                f"ritmo_ready {ready}",
                "# HELP ritmo_guilds Number of Discord guilds connected to the bot.",
                "# TYPE ritmo_guilds gauge",
                f"ritmo_guilds {status['guilds']}",
                "# HELP ritmo_active_players Number of active music players.",
                "# TYPE ritmo_active_players gauge",
                f"ritmo_active_players {status['activePlayers']}",
                "# HELP ritmo_queued_tracks Number of tracks waiting in queues.",
                "# TYPE ritmo_queued_tracks gauge",
                f"ritmo_queued_tracks {status['queuedTracks']}",
                "# HELP ritmo_playback_errors Total playback errors observed.",
                "# TYPE ritmo_playback_errors counter",
                f"ritmo_playback_errors {status['playbackErrors']}",
                "# HELP ritmo_lavalink_connected Whether Lavalink is connected.",
                "# TYPE ritmo_lavalink_connected gauge",
                f"ritmo_lavalink_connected {lavalink}",
                "# HELP ritmo_lavalink_reconnections Lavalink reconnections observed.",
                "# TYPE ritmo_lavalink_reconnections counter",
                f"ritmo_lavalink_reconnections {status['lavalinkReconnections']}",
                "# HELP ritmo_latency_ms Discord gateway latency in milliseconds.",
                "# TYPE ritmo_latency_ms gauge",
                f"ritmo_latency_ms {status['latencyMs'] if status['latencyMs'] is not None else 0}",
                "# HELP ritmo_uptime_seconds Process uptime in seconds.",
                "# TYPE ritmo_uptime_seconds gauge",
                f"ritmo_uptime_seconds {status['uptimeSeconds']}",
                "",
            ]
        )

    @app.get("/auth/discord", include_in_schema=False)
    async def discord_login(request: Request) -> RedirectResponse:
        state = secrets.token_urlsafe(32)
        request.session["oauth_state"] = state
        query = httpx.QueryParams(
            {
                "client_id": settings.client_id,
                "redirect_uri": settings.redirect_uri,
                "response_type": "code",
                "scope": "identify guilds",
                "state": state,
            }
        )
        return RedirectResponse(f"{DISCORD_AUTHORIZE}?{query}", status_code=302)

    @app.get("/auth/discord/callback", include_in_schema=False)
    async def discord_callback(
        request: Request,
        code: str | None = None,
        state: str | None = None,
        error: str | None = None,
    ) -> RedirectResponse:
        expected_state = request.session.pop("oauth_state", None)
        if error or not code or not state or not isinstance(expected_state, str):
            raise HTTPException(status_code=400, detail="A autorização Discord foi cancelada.")
        if not hmac.compare_digest(state, expected_state):
            raise HTTPException(
                status_code=400, detail="Estado OAuth inválido. Tente entrar novamente."
            )

        try:
            async with httpx.AsyncClient(timeout=12) as client:
                token_response = await client.post(
                    f"{DISCORD_OAUTH}/token",
                    data={
                        "client_id": settings.client_id,
                        "client_secret": settings.client_secret,
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": settings.redirect_uri,
                    },
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
                token_response.raise_for_status()
                access_token = token_response.json()["access_token"]
                headers = {"Authorization": f"Bearer {access_token}"}
                user_response = await client.get(f"{DISCORD_API}/users/@me", headers=headers)
                user_response.raise_for_status()
                guild_response = await client.get(
                    f"{DISCORD_API}/users/@me/guilds", headers=headers
                )
                guild_response.raise_for_status()
        except (httpx.HTTPError, KeyError, ValueError) as exception:
            logger.warning("Falha no login OAuth do painel: %s", exception)
            raise HTTPException(
                status_code=502,
                detail="Não foi possível validar sua conta Discord.",
            ) from exception

        user = user_response.json()
        user_id = int(user["id"])
        manageable_guilds: dict[int, str] = {}
        for guild_data in guild_response.json():
            try:
                guild_id = int(guild_data["id"])
            except (TypeError, ValueError, KeyError):
                continue
            if bot.get_guild(guild_id) is not None:
                manageable_guilds[guild_id] = str(guild_data.get("name", "Servidor"))

        now = time.time()
        await session_store.delete_expired(now)

        display_name = str(user.get("global_name") or user.get("username") or "Discord")
        session_id = secrets.token_urlsafe(32)
        dashboard_session = DashboardSession(
            user_id=user_id,
            username=str(user.get("username") or display_name),
            display_name=display_name,
            avatar_url=_avatar_url(str(user_id), user.get("avatar")),
            csrf_token=secrets.token_urlsafe(32),
            guilds=manageable_guilds,
            expires_at=now + SESSION_LIFETIME_SECONDS,
        )
        await session_store.save(session_id, dashboard_session)
        request.session.clear()
        request.session["sid"] = session_id
        return RedirectResponse("/panel", status_code=303)

    @app.get("/api/session")
    async def get_session(request: Request) -> dict[str, object]:
        current = await _session(request)
        return {
            "id": current.user_id,
            "username": current.username,
            "displayName": current.display_name,
            "avatarUrl": current.avatar_url,
            "csrfToken": current.csrf_token,
        }

    @app.get("/api/guilds")
    async def get_guilds(request: Request) -> list[dict[str, object]]:
        current = await _session(request)
        music = _music_cog()
        result: list[dict[str, object]] = []
        for guild_id, name in current.guilds.items():
            guild = bot.get_guild(guild_id)
            if guild is None:
                continue
            access = await _resolve_request_access(request, guild, current)
            if access == "none":
                continue
            player = music.players.get(guild_id)
            result.append(
                {
                    "id": guild_id,
                    "name": name,
                    "iconUrl": guild.icon.url if guild.icon else None,
                    "connected": bool(
                        player is not None and not player.closed and player.is_connected()
                    ),
                    "accessLevel": access,
                }
            )
        return result

    @app.get("/api/guilds/{guild_id}/player")
    async def get_player(guild_id: int, request: Request) -> dict[str, object]:
        _, guild = await _authorized_guild(request, guild_id)
        return _player_payload(guild, _music_cog())

    @app.get("/api/guilds/{guild_id}/settings")
    async def get_settings(guild_id: int, request: Request) -> dict[str, object]:
        await _authorized_guild(request, guild_id, require_admin=True)
        configured = await _music_cog().guild_settings_store.get(guild_id)
        return _settings_payload(configured)

    @app.patch("/api/guilds/{guild_id}/settings")
    async def update_settings(
        guild_id: int,
        payload: GuildSettingsPatch,
        request: Request,
        x_csrf_token: str | None = Header(default=None),
    ) -> dict[str, object]:
        current, guild = await _authorized_guild(request, guild_id, require_admin=True)
        _check_csrf(request, current, x_csrf_token)
        _limit_requests(current.user_id, "settings", MUTATIONS_PER_MINUTE)
        changes = payload.model_dump(exclude_unset=True)
        if "admin_role_ids" in changes:
            changes["admin_role_ids"] = tuple(changes["admin_role_ids"] or ())
        before, after = await _music_cog().guild_settings_store.update(guild_id, changes)
        before_dict = before.to_dict()
        after_dict = after.to_dict()
        changed = {
            key: {"before": before_dict[key], "after": after_dict[key]}
            for key in after_dict
            if before_dict[key] != after_dict[key]
        }
        if changed:
            event = await audit_store.record(
                guild_id,
                current.user_id,
                "settings.updated",
                dict(changed),
            )
            await _publish_audit_event(guild, after, event)
        return _settings_payload(after)

    @app.get("/api/guilds/{guild_id}/audit")
    async def get_audit(guild_id: int, request: Request) -> list[dict[str, object]]:
        await _authorized_guild(request, guild_id, require_admin=True)
        return [event.to_dict() for event in await audit_store.list(guild_id)]

    @app.post("/api/guilds/{guild_id}/settings/reset")
    async def reset_settings(
        guild_id: int,
        request: Request,
        x_csrf_token: str | None = Header(default=None),
    ) -> dict[str, object]:
        current, guild = await _authorized_guild(request, guild_id, require_admin=True)
        _check_csrf(request, current, x_csrf_token)
        _limit_requests(current.user_id, "settings", MUTATIONS_PER_MINUTE)
        before, after = await _music_cog().guild_settings_store.reset(guild_id)
        event = await audit_store.record(
            guild_id,
            current.user_id,
            "settings.reset",
            {"before": before.to_dict(), "after": after.to_dict()},
        )
        await _publish_audit_event(guild, after, event)
        return _settings_payload(after)

    @app.websocket("/ws/guilds/{guild_id}/player")
    async def player_stream(guild_id: int, websocket: WebSocket) -> None:
        """Stream autenticado do player para atualizar o painel sem esperar polling."""
        if websocket.headers.get("origin") != settings.origin:
            await websocket.close(code=4403, reason="Origem não permitida")
            return
        try:
            current = await _session(websocket)
            guild = bot.get_guild(guild_id)
            if guild is None:
                await websocket.close(code=4403, reason="Servidor indisponível")
                return
            if await _resolve_request_access(websocket, guild, current) == "none":
                await websocket.close(code=4403, reason="Você não pertence a este servidor")
                return
            music = _music_cog()
        except HTTPException:
            await websocket.close(code=4401, reason="Sessão inválida ou expirada")
            return

        stream_key = (guild_id, current.user_id)
        async with active_streams_lock:
            guild_stream_count = sum(
                count for (active_guild_id, _), count in active_streams.items()
                if active_guild_id == guild_id
            )
            user_stream_count = active_streams.get(stream_key, 0)
            if guild_stream_count >= WEBSOCKET_MAX_PER_GUILD or user_stream_count >= WEBSOCKET_MAX_PER_USER:
                await websocket.close(code=4429, reason="Limite de conexões atingido")
                return
            active_streams[stream_key] = user_stream_count + 1

        await websocket.accept()
        previous: str | None = None
        poll_delay = 1.5
        next_access_check = time.monotonic() + WEBSOCKET_ACCESS_RECHECK_SECONDS
        try:
            while True:
                if time.monotonic() >= next_access_check:
                    session_id = websocket.session.get("sid")
                    if not isinstance(session_id, str) or await session_store.get(session_id) is None:
                        await websocket.close(code=4401, reason="Sessão encerrada")
                        return
                    if await _resolve_request_access(websocket, guild, current, force=True) == "none":
                        await websocket.close(code=4403, reason="Acesso ao servidor revogado")
                        return
                    next_access_check = time.monotonic() + WEBSOCKET_ACCESS_RECHECK_SECONDS
                payload = _player_payload(guild, music)
                serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False)
                if serialized != previous:
                    await websocket.send_json({"type": "player", "data": payload})
                    previous = serialized
                    poll_delay = 1.5
                else:
                    poll_delay = min(poll_delay * 1.5, 6.0)
                await asyncio.sleep(poll_delay)
        except WebSocketDisconnect:
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Falha no stream WebSocket do servidor %s", guild_id)
            await websocket.close(code=1011, reason="Falha interna")
        finally:
            async with active_streams_lock:
                remaining = active_streams.get(stream_key, 0) - 1
                if remaining > 0:
                    active_streams[stream_key] = remaining
                else:
                    active_streams.pop(stream_key, None)

    @app.get("/api/guilds/{guild_id}/xp")
    async def get_xp(guild_id: int, request: Request) -> dict[str, object]:
        current, guild = await _authorized_guild(request, guild_id)
        music = _music_cog()
        profile = await music.xp_store.get_profile(guild_id, current.user_id)
        leaderboard: list[dict[str, object]] = []
        for position, (user_id, entry) in enumerate(
            await music.xp_store.get_leaderboard(guild_id, limit=10),
            start=1,
        ):
            display_name = await _member_display_name(guild, user_id, entry.display_name)
            leaderboard.append(
                {
                    **entry.to_dict(),
                    "rank": position,
                    "displayName": display_name,
                }
            )
        return {"profile": profile.to_dict(), "leaderboard": leaderboard}

    @app.get("/api/guilds/{guild_id}/history")
    async def get_history(guild_id: int, request: Request) -> list[dict[str, object]]:
        await _authorized_guild(request, guild_id)
        entries = await _music_cog().history_store.recent(guild_id, limit=25)
        return [entry.to_dict() for entry in entries]

    @app.get("/api/guilds/{guild_id}/stats")
    async def get_stats(guild_id: int, request: Request) -> dict[str, object]:
        await _authorized_guild(request, guild_id)
        return (await _music_cog().history_store.stats(guild_id, limit=10)).to_dict()

    @app.get("/api/guilds/{guild_id}/lyrics")
    async def get_lyrics(guild_id: int, request: Request) -> dict[str, str]:
        await _authorized_guild(request, guild_id)
        player = _music_cog().players.get(guild_id)
        if player is None or player.current is None:
            raise HTTPException(status_code=409, detail="Não há uma faixa tocando agora.")
        try:
            return {"lyrics": await _music_cog().current_lyrics(player)}
        except MusicError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/guilds/{guild_id}/play")
    async def play_track(
        guild_id: int,
        payload: PlayRequest,
        request: Request,
        x_csrf_token: str | None = Header(default=None),
    ) -> dict[str, object]:
        current, guild = await _authorized_guild(request, guild_id)
        _check_csrf(request, current, x_csrf_token)
        _limit_requests(current.user_id, "play", PLAY_REQUESTS_PER_MINUTE)
        music = _music_cog()
        try:
            music.validate_query(payload.query)
        except MusicError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

        initial_channel = _voice_channel(guild, current, music, music.players.get(guild_id))
        requester = DashboardRequester(current.user_id, current.display_name)
        try:
            tracks = await music.find_tracks(payload.query.strip(), requester)
        except MusicError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        current_channel = _voice_channel(guild, current, music, music.players.get(guild_id))
        if initial_channel.id != current_channel.id:
            raise HTTPException(status_code=409, detail="Seu canal de voz mudou. Tente novamente.")
        try:
            await music.enqueue_tracks(guild, current_channel, tracks)
        except MusicError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        await music.award_request_xp(guild_id, current.user_id, current.display_name)
        return _player_payload(guild, music)

    @app.post("/api/guilds/{guild_id}/control")
    async def control_player(
        guild_id: int,
        payload: ControlRequest,
        request: Request,
        x_csrf_token: str | None = Header(default=None),
    ) -> dict[str, object]:
        current, guild = await _authorized_guild(request, guild_id)
        _check_csrf(request, current, x_csrf_token)
        _limit_requests(current.user_id, "control", MUTATIONS_PER_MINUTE)
        music = _music_cog()
        player = music.players.get(guild_id)
        if player is None or player.closed or not player.is_connected():
            raise HTTPException(status_code=409, detail="Não há uma sessão de música ativa.")
        _voice_channel(guild, current, music, player)

        if payload.action in {"stop", "clear", "leave", "remove_many", "move", "jump"}:
            member = await _member_for_session(guild, current)
            settings_value = await music.guild_settings_store.get(guild_id)
            access = await _resolve_request_access(request, guild, current)
            if member is None or (not music.is_dj(member, settings_value) and access != "admin"):
                raise HTTPException(
                    status_code=403,
                    detail="Apenas o DJ ou um moderador pode executar esse controle.",
                )
        elif payload.action == "skip":
            member = await _member_for_session(guild, current)
            if member is None:
                raise HTTPException(status_code=403, detail="Não foi possível validar seu membro.")
            try:
                music.ensure_skip_permission(member, player)
            except MusicError as error:
                raise HTTPException(status_code=403, detail=str(error)) from error

        try:
            if payload.action == "pause":
                await player.pause_async()
            elif payload.action == "resume":
                await player.resume_async()
            elif payload.action == "skip":
                await player.skip_async()
            elif payload.action == "stop":
                await player.stop_async()
            elif payload.action == "leave":
                await player.disconnect()
                if player.task is not None and player.task is not asyncio.current_task():
                    try:
                        await asyncio.wait_for(player.task, timeout=5)
                    except (TimeoutError, asyncio.TimeoutError, asyncio.CancelledError):
                        player.task.cancel()
                music.players.pop(guild_id, None)
            elif payload.action == "shuffle":
                player.shuffle_queue()
            elif payload.action == "clear":
                player.clear_queue()
            elif payload.action == "remove":
                if payload.position is None:
                    raise MusicError("Informe a posição da faixa.")
                player.remove_from_queue(payload.position)
            elif payload.action == "remove_many":
                if payload.positions is None:
                    raise MusicError("Informe as posições das faixas.")
                player.remove_many_from_queue(payload.positions)
            elif payload.action == "move":
                if payload.position is None or payload.destination is None:
                    raise MusicError("Informe a posição atual e a nova posição da faixa.")
                player.move_in_queue(payload.position, payload.destination)
            elif payload.action == "jump":
                if payload.position is None:
                    raise MusicError("Informe a posição da faixa que deseja tocar em seguida.")
                player.jump_to_queue_position(payload.position)
                if player.current is not None:
                    await player.skip_async()
            elif payload.action == "loop":
                if payload.loop_mode is None:
                    raise MusicError("Escolha um modo de repetição.")
                player.set_loop_mode(payload.loop_mode)
            elif payload.action == "filter":
                if payload.filter_mode is None:
                    raise MusicError("Escolha um filtro de áudio.")
                await player.set_filter_async(payload.filter_mode)
            elif payload.action == "autoplay":
                if not player.uses_lavalink:
                    raise MusicError("O autoplay precisa do backend Lavalink ativado.")
                if payload.autoplay_mode is None:
                    raise MusicError("Escolha um modo de autoplay.")
                player.voice.autoplay = getattr(wavelink.AutoPlayMode, payload.autoplay_mode)
                player.autoplay_mode = payload.autoplay_mode
            elif payload.action == "seek":
                if payload.position_seconds is None:
                    raise MusicError("Informe a posição desejada.")
                await player.seek_async(payload.position_seconds)
        except MusicError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

        await music.persist_queue(guild_id, player)
        await music.refresh_now_playing(player)
        return _player_payload(guild, music)

    @app.post("/api/guilds/{guild_id}/volume")
    async def set_volume(
        guild_id: int,
        payload: VolumeRequest,
        request: Request,
        x_csrf_token: str | None = Header(default=None),
    ) -> dict[str, object]:
        current, guild = await _authorized_guild(request, guild_id)
        _check_csrf(request, current, x_csrf_token)
        _limit_requests(current.user_id, "control", MUTATIONS_PER_MINUTE)
        music = _music_cog()
        player = music.players.get(guild_id)
        if player is None or player.closed or not player.is_connected():
            raise HTTPException(status_code=409, detail="Não há uma sessão de música ativa.")
        _voice_channel(guild, current, music, player)
        await player.set_volume_async(payload.level)
        await music.refresh_now_playing(player)
        return _player_payload(guild, music)

    @app.post("/api/auth/logout")
    async def logout(
        request: Request,
        x_csrf_token: str | None = Header(default=None),
    ) -> dict[str, bool]:
        current = await _session(request)
        _check_csrf(request, current, x_csrf_token)
        session_id = request.session.get("sid")
        if isinstance(session_id, str):
            await session_store.delete(session_id)
        request.session.clear()
        return {"ok": True}

    app.mount("/", StaticFiles(directory=WEB_DIRECTORY, html=True), name="site")
    return app
