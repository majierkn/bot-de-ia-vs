"""Comandos e reprodução de música por servidor."""

from __future__ import annotations

import asyncio
import logging
import os
import random
import sqlite3
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol, cast
from urllib.parse import urlsplit

import discord
import wavelink
import yt_dlp
from discord import app_commands
from discord.ext import commands

from cogs.favorites_store import MusicFavoritesStore
from cogs.guild_settings_store import GuildSettings, GuildSettingsStore
from cogs.history_store import MusicHistoryStore
from cogs.playlists_store import MusicPlaylistsStore, PlaylistTrack
from cogs.queue_store import MusicQueueStore, QueueEntry
from cogs.xp_store import MusicXPStore

logger = logging.getLogger(__name__)

MAX_QUEUE_SIZE = 100
MAX_PLAYLIST_SIZE = 25
IDLE_DISCONNECT_SECONDS = 300
LAVALINK_RECONNECT_GRACE_SECONDS = 60
REQUEST_XP = 5
REQUEST_XP_COOLDOWN_SECONDS = 60
LISTENING_XP_CHECK_SECONDS = 10
LISTENING_XP_PER_MINUTE = 1
AUTOCOMPLETE_CACHE_SECONDS = 30
AUTOCOMPLETE_CACHE_SIZE = 128
ALLOWED_MEDIA_HOSTS = (
    "youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
    "soundcloud.com",
    "spotify.com",
    "apple.com",
    "deezer.com",
    "tidal.com",
)
LOOP_LABELS = {"off": "Desligada", "track": "Esta faixa", "queue": "Fila"}
AUTOPLAY_LABELS = {
    "disabled": "Desligado",
    "partial": "Próxima faixa",
    "enabled": "Recomendações",
}
YTDL_OPTIONS: dict[str, Any] = {
    "format": "bestaudio/best",
    "quiet": True,
    "no_warnings": True,
    "default_search": "ytsearch1",
    "skip_download": True,
    "extract_flat": "in_playlist",
    "playlistend": MAX_PLAYLIST_SIZE + 1,
    "source_address": "0.0.0.0",
}
YTDLP_JS_RUNTIME = os.getenv("YTDLP_JS_RUNTIME", "").strip().lower()
if YTDLP_JS_RUNTIME in {"deno", "node"}:
    YTDL_OPTIONS["js_runtimes"] = {YTDLP_JS_RUNTIME: {}}
FFMPEG_BEFORE_OPTIONS = "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
FFMPEG_OPTIONS = "-vn"


class MusicError(Exception):
    """Erro que pode ser apresentado diretamente ao usuário."""


class TrackRequester(Protocol):
    @property
    def id(self) -> int: ...

    @property
    def display_name(self) -> str: ...


@dataclass(frozen=True, slots=True)
class Track:
    title: str
    webpage_url: str
    duration: int | None
    requester: str
    requester_id: int
    thumbnail: str | None = None
    lavalink_track: wavelink.Playable | None = None


@dataclass(slots=True)
class GuildPlayer:
    voice: Any
    queue: deque[Track]
    volume: float = 0.5
    loop_mode: Literal["off", "track", "queue"] = "off"
    current: Track | None = None
    text_channel_id: int | None = None
    wake: asyncio.Event | None = None
    track_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    now_playing_message: discord.Message | None = None
    now_playing_view: PlaybackControls | None = None
    skip_requested: bool = False
    lavalink_error: Exception | None = None
    queue_loaded: bool = False
    autoplay_mode: Literal["disabled", "partial", "enabled"] = "disabled"
    closed: bool = False
    queue_limit: int = MAX_QUEUE_SIZE

    @classmethod
    def create(cls, voice: Any) -> GuildPlayer:
        return cls(voice=voice, queue=deque(), wake=asyncio.Event())

    @property
    def uses_lavalink(self) -> bool:
        return isinstance(self.voice, wavelink.Player)

    def is_connected(self) -> bool:
        return self.voice.connected if self.uses_lavalink else self.voice.is_connected()

    def is_playing(self) -> bool:
        return self.voice.playing if self.uses_lavalink else self.voice.is_playing()

    def is_paused(self) -> bool:
        return self.voice.paused if self.uses_lavalink else self.voice.is_paused()

    def enqueue(self, tracks: list[Track]) -> None:
        if len(self.queue) + len(tracks) > self.queue_limit:
            raise MusicError(f"A fila aceita no máximo {self.queue_limit} faixas.")
        self.queue.extend(tracks)

    def pause(self) -> None:
        if not self.is_playing() or self.is_paused():
            raise MusicError("A música já está pausada.")
        self.voice.pause()

    def resume(self) -> None:
        if not self.is_paused():
            raise MusicError("A reprodução não está pausada.")
        self.voice.resume()

    def skip(self) -> None:
        if self.current is None:
            raise MusicError("Não há uma música tocando agora.")
        self.skip_requested = True
        if self.is_playing() or self.is_paused():
            self.voice.stop()
        if self.wake is not None:
            self.wake.set()

    def stop(self) -> int:
        removed = self.clear_queue()
        self.loop_mode = "off"
        self.skip_requested = True
        if self.is_playing() or self.is_paused():
            self.voice.stop()
        self.current = None
        if self.wake is not None:
            self.wake.set()
        return removed

    def clear_queue(self) -> int:
        removed = len(self.queue)
        self.queue.clear()
        return removed

    def shuffle_queue(self) -> None:
        if len(self.queue) < 2:
            raise MusicError("Adicione pelo menos duas faixas à fila para embaralhar.")
        tracks = list(self.queue)
        random.shuffle(tracks)
        self.queue = deque(tracks)

    def remove_from_queue(self, position: int) -> Track:
        if position < 1 or position > len(self.queue):
            raise MusicError("Não existe uma música nessa posição da fila.")
        tracks = list(self.queue)
        removed = tracks.pop(position - 1)
        self.queue = deque(tracks)
        return removed

    def move_in_queue(self, origin: int, destination: int) -> Track:
        if origin < 1 or origin > len(self.queue) or destination < 1 or destination > len(self.queue):
            raise MusicError("Não existe uma música nessa posição da fila.")
        if origin == destination:
            raise MusicError("A faixa já está nessa posição.")
        tracks = list(self.queue)
        track = tracks.pop(origin - 1)
        tracks.insert(destination - 1, track)
        self.queue = deque(tracks)
        return track

    def set_loop_mode(self, mode: Literal["off", "track", "queue"]) -> None:
        self.loop_mode = mode

    def set_volume(self, level: int) -> None:
        if not 5 <= level <= 100:
            raise MusicError("O volume deve ficar entre 5% e 100%.")
        self.volume = level / 100
        source = getattr(self.voice, "source", None)
        if isinstance(source, discord.PCMVolumeTransformer):
            cast(discord.PCMVolumeTransformer[discord.AudioSource], source).volume = self.volume

    async def pause_async(self) -> None:
        if self.uses_lavalink:
            if not self.is_playing() or self.is_paused():
                raise MusicError("A música já está pausada.")
            await self.voice.pause(True)
        else:
            self.pause()

    async def resume_async(self) -> None:
        if self.uses_lavalink:
            if not self.is_paused():
                raise MusicError("A reprodução não está pausada.")
            await self.voice.pause(False)
        else:
            self.resume()

    async def skip_async(self) -> None:
        if self.current is None:
            raise MusicError("Não há uma música tocando agora.")
        self.skip_requested = True
        if self.uses_lavalink:
            await self.voice.skip(force=True)
            self.track_event.set()
        elif self.is_playing() or self.is_paused():
            self.voice.stop()
        if self.wake is not None:
            self.wake.set()

    async def stop_async(self) -> int:
        removed = self.clear_queue()
        self.loop_mode = "off"
        self.skip_requested = True
        if self.uses_lavalink:
            if self.is_playing() or self.is_paused():
                await self.voice.skip(force=True)
            self.track_event.set()
        elif self.is_playing() or self.is_paused():
            self.voice.stop()
        self.current = None
        if self.wake is not None:
            self.wake.set()
        return removed

    async def set_volume_async(self, level: int) -> None:
        if not 5 <= level <= 100:
            raise MusicError("O volume deve ficar entre 5% e 100%.")
        self.volume = level / 100
        if self.uses_lavalink:
            await self.voice.set_volume(level)
        else:
            self.set_volume(level)

    async def seek_async(self, position_seconds: int) -> None:
        if not self.uses_lavalink:
            raise MusicError("Avançar na faixa precisa do backend Lavalink ativado.")
        if self.current is None or self.current.duration is None:
            raise MusicError("A faixa atual não tem uma duração compatível com seek.")
        if not 0 <= position_seconds <= self.current.duration:
            raise MusicError("A posição precisa ficar dentro da duração da faixa.")
        await self.voice.seek(position_seconds * 1000)

    async def set_filter_async(self, mode: str) -> None:
        if not self.uses_lavalink:
            raise MusicError("Os filtros de áudio precisam do backend Lavalink ativado.")
        filters = self.voice.filters
        filters.reset()
        if mode == "nightcore":
            filters.timescale.set(speed=1.25, pitch=1.25, rate=1.0)
        elif mode == "vaporwave":
            filters.timescale.set(speed=0.8, pitch=0.8, rate=1.0)
        elif mode == "bassboost":
            filters.equalizer.set(
                bands=[
                    {"band": 0, "gain": 0.2},
                    {"band": 1, "gain": 0.2},
                    {"band": 2, "gain": 0.15},
                    {"band": 3, "gain": 0.1},
                ]
            )
        elif mode == "karaoke":
            filters.karaoke.set(level=1.0, mono_level=1.0)
        elif mode != "off":
            raise MusicError("Filtro de áudio desconhecido.")
        await self.voice.set_filters(filters)

    async def disconnect(self) -> None:
        self.closed = True
        if self.uses_lavalink:
            await self.stop_async()
        else:
            self.stop()
        if self.is_connected():
            if self.uses_lavalink:
                await self.voice.disconnect()
            else:
                await self.voice.disconnect(force=True)


class Music(commands.GroupCog, group_name="music", group_description="Reprodução de música"):
    """Busca, reproduz e controla uma fila de música em cada servidor."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._autocomplete_cache: OrderedDict[tuple[int, str], tuple[float, list[str]]] = OrderedDict()
        for command in self.__cog_app_commands__:
            command.guild_only = True
        self.players: dict[int, GuildPlayer] = {}
        self.connect_locks: dict[int, asyncio.Lock] = {}
        self.queue_locks: dict[int, asyncio.Lock] = {}
        self.member_voice_channels: dict[tuple[int, int], int] = {}
        self.xp_store = MusicXPStore()
        self.history_store = MusicHistoryStore()
        self.favorites_store = MusicFavoritesStore()
        self.guild_settings_store = GuildSettingsStore()
        self.playlists_store = MusicPlaylistsStore()
        self.queue_store = MusicQueueStore()
        self.xp_task: asyncio.Task[None] | None = None
        self.request_xp_cooldowns: dict[tuple[int, int], float] = {}
        self.listening_seconds: dict[tuple[int, int], float] = {}
        self.playback_errors = 0

    async def cog_load(self) -> None:
        await self.xp_store.initialize()
        await self.history_store.initialize()
        await self.favorites_store.initialize()
        await self.guild_settings_store.initialize()
        await self.playlists_store.initialize()
        await self.queue_store.initialize()
        self.xp_task = asyncio.create_task(
            self._track_listening_xp(),
            name="music-listening-xp",
        )

    async def award_request_xp(
        self,
        guild_id: int,
        user_id: int,
        display_name: str = "",
    ) -> bool:
        settings = await self.guild_settings_store.get(guild_id)
        if not settings.xp_enabled:
            return False
        key = (guild_id, user_id)
        now = time.monotonic()
        last_award = self.request_xp_cooldowns.get(key, 0.0)
        if now - last_award < REQUEST_XP_COOLDOWN_SECONDS:
            return False

        self.request_xp_cooldowns[key] = now
        try:
            await self.xp_store.add_xp(
                guild_id,
                user_id,
                REQUEST_XP,
                display_name=display_name,
            )
        except sqlite3.Error:
            self.request_xp_cooldowns.pop(key, None)
            logger.exception("Não foi possível salvar XP do pedido de música.")
            return False
        return True

    async def _track_listening_xp(self) -> None:
        previous_tick = time.monotonic()
        while True:
            await asyncio.sleep(LISTENING_XP_CHECK_SECONDS)
            now = time.monotonic()
            elapsed = min(now - previous_tick, LISTENING_XP_CHECK_SECONDS * 2)
            previous_tick = now
            await self._record_listening_interval(elapsed)

    async def _record_listening_interval(self, elapsed: float) -> None:
        present_members: set[tuple[int, int]] = set()
        listening_members: dict[tuple[int, int], str] = {}

        for guild_id, player in tuple(self.players.items()):
            settings = await self.guild_settings_store.get(guild_id)
            if not settings.xp_enabled:
                continue
            if player.closed or not player.is_connected():
                continue
            playing = player.current is not None and player.is_playing()
            eligible_members: list[discord.Member] = []
            for member in player.voice.channel.members:
                if member.bot or member.voice is None:
                    continue
                key = (guild_id, member.id)
                present_members.add(key)
                if not member.voice.self_deaf and not member.voice.deaf:
                    eligible_members.append(member)
            if playing and len(eligible_members) >= 2:
                for member in eligible_members:
                    listening_members[(guild_id, member.id)] = member.display_name

        for key in tuple(self.listening_seconds):
            if key not in present_members:
                self.listening_seconds.pop(key, None)

        for (guild_id, user_id), display_name in listening_members.items():
            key = (guild_id, user_id)
            total_seconds = self.listening_seconds.get(key, 0.0) + elapsed
            earned_minutes = int(total_seconds // 60)
            self.listening_seconds[key] = total_seconds % 60
            if earned_minutes:
                try:
                    await self.xp_store.add_xp(
                        guild_id,
                        user_id,
                        earned_minutes * LISTENING_XP_PER_MINUTE,
                        display_name=display_name,
                    )
                except sqlite3.Error:
                    logger.exception("Não foi possível salvar XP de escuta.")

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Os comandos de música só funcionam dentro de um servidor.",
                ephemeral=True,
            )
            return False
        settings = await self.guild_settings_store.get(interaction.guild.id)
        if (
            settings.command_channel_id is not None
            and interaction.channel_id != settings.command_channel_id
        ):
            await interaction.response.send_message(
                f"Use os comandos no canal <#{settings.command_channel_id}>.",
                ephemeral=True,
            )
            return False
        return True

    @app_commands.command(name="help", description="Mostra os comandos de música disponíveis.")
    async def help_command(self, interaction: discord.Interaction[commands.Bot]) -> None:
        music_group = self.bot.tree.get_command("music")
        if not isinstance(music_group, app_commands.Group):
            await interaction.response.send_message(
                "A lista de comandos não está disponível no momento.",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title="Comandos do Ritmo",
            description="Controle a música da sua comunidade com comandos de aplicativo.",
            color=discord.Color.from_rgb(217, 244, 91),
        )
        categories = {
            "Reprodução": {
                "play",
                "join",
                "pause",
                "resume",
                "skip",
                "stop",
                "leave",
                "nowplaying",
            },
            "Fila": {"queue", "seek", "volume", "loop", "shuffle", "remove", "clear"},
            "Recursos": {
                "status",
                "autoplay",
                "filter",
                "saveplaylist",
                "playlists",
                "loadplaylist",
                "favorite",
            },
            "Comunidade": {"rank", "leaderboard"},
            "Ajuda": {"help"},
        }
        commands_by_name = {command.name: command for command in music_group.commands}
        for category, names in categories.items():
            lines = [
                f"`/music {name}` — {commands_by_name[name].description}"
                for name in names
                if name in commands_by_name
            ]
            if lines:
                embed.add_field(name=category, value="\n".join(sorted(lines)), inline=False)
        embed.set_footer(text="Use os comandos no servidor onde o bot está conectado.")
        embed.add_field(
            name="Atalhos novos",
            value=(
                "`/play` é o atalho de `/music play`; `/queue view`, `/queue shuffle` e "
                "`/queue clear` são atalhos de fila; `/playlist save`, `/playlist list` e "
                "`/playlist load` encurtam os nomes antigos. `/music-admin settings` e "
                "`/music-admin set` configuram o servidor."
            ),
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @staticmethod
    def validate_query(query: str) -> None:
        candidate = query.strip()
        if not candidate:
            raise MusicError("Digite o nome de uma música ou um link compatível.")
        if "://" not in candidate:
            return

        parsed = urlsplit(candidate)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme not in {"http", "https"} or not any(
            hostname == host or hostname.endswith(f".{host}") for host in ALLOWED_MEDIA_HOSTS
        ):
            raise MusicError(
                "Por segurança, aceito links de YouTube, SoundCloud, Spotify, Apple Music, Deezer ou Tidal; também pode buscar pelo nome."
            )

    @staticmethod
    def _extract(query: str, *, single: bool = False) -> dict[str, Any] | None:
        options = dict(YTDL_OPTIONS)
        options["noplaylist"] = single
        with yt_dlp.YoutubeDL(cast(Any, options)) as downloader:
            result = downloader.extract_info(query, download=False)
        return cast(dict[str, Any] | None, result)

    @staticmethod
    def _track_from_info(info: dict[str, Any], requester: TrackRequester) -> Track | None:
        webpage_url = info.get("webpage_url") or info.get("original_url")
        media_id = info.get("id")
        extractor = str(info.get("extractor_key", "")).lower()
        if not webpage_url and media_id and "youtube" in extractor:
            webpage_url = f"https://www.youtube.com/watch?v={media_id}"
        if not webpage_url:
            candidate_url = info.get("url")
            if isinstance(candidate_url, str) and candidate_url.startswith(("http://", "https://")):
                webpage_url = candidate_url
        if not webpage_url:
            return None

        duration = info.get("duration")
        return Track(
            title=str(info.get("title") or "Faixa sem título")[:200],
            webpage_url=str(webpage_url),
            duration=int(duration) if isinstance(duration, (int, float)) else None,
            requester=requester.display_name,
            requester_id=requester.id,
            thumbnail=info.get("thumbnail"),
        )

    async def find_tracks(self, query: str, requester: TrackRequester) -> list[Track]:
        service = getattr(self.bot, "lavalink_service", None)
        if service is not None and service.connected:
            try:
                results = await wavelink.Playable.search(query)
                entries = list(getattr(results, "tracks", results))[:MAX_PLAYLIST_SIZE]
                tracks = [
                    Track(
                        title=str(entry.title)[:200],
                        webpage_url=str(entry.uri),
                        duration=round(entry.length / 1000) if entry.length else None,
                        requester=requester.display_name,
                        requester_id=requester.id,
                        thumbnail=getattr(entry, "artwork", None),
                        lavalink_track=entry,
                    )
                    for entry in entries
                ]
                if tracks:
                    return tracks
            except Exception as error:
                logger.warning("Lavalink falhou ao buscar uma faixa; usando fallback: %s", error)

        try:
            info = await asyncio.to_thread(self._extract, query)
        except Exception as error:
            logger.warning("yt-dlp falhou ao buscar uma faixa: %s", error)
            raise MusicError(
                "Não consegui encontrar essa música. Tente outro termo ou link."
            ) from error

        if not info:
            raise MusicError("Não encontrei resultados para essa busca.")

        entries = info.get("entries")
        if entries is None:
            entries = [info]
        tracks = [
            track
            for entry in entries
            if isinstance(entry, dict)
            if (track := self._track_from_info(cast(dict[str, Any], entry), requester)) is not None
        ][:MAX_PLAYLIST_SIZE]
        if not tracks:
            raise MusicError("Essa fonte não retornou faixas reproduzíveis.")
        return tracks

    async def play_suggestions(
        self,
        guild_id: int,
        user: discord.abc.User,
        query: str,
    ) -> list[str]:
        normalized = query.strip()
        if len(normalized) < 2:
            return []
        cache_key = (guild_id, normalized.casefold())
        now = time.monotonic()
        cached = self._autocomplete_cache.get(cache_key)
        if cached is not None and now - cached[0] < AUTOCOMPLETE_CACHE_SECONDS:
            self._autocomplete_cache.move_to_end(cache_key)
            return cached[1]
        try:
            results = await asyncio.wait_for(
                self.find_tracks(f"ytsearch5:{normalized}", user), timeout=1.5
            )
        except (TimeoutError, asyncio.TimeoutError, MusicError):
            return []
        suggestions = list(dict.fromkeys(track.title[:100] for track in results))[:25]
        self._autocomplete_cache[cache_key] = (now, suggestions)
        self._autocomplete_cache.move_to_end(cache_key)
        while len(self._autocomplete_cache) > AUTOCOMPLETE_CACHE_SIZE:
            self._autocomplete_cache.popitem(last=False)
        return suggestions

    async def _resolve_stream(self, track: Track) -> str:
        try:
            info = await asyncio.to_thread(self._extract, track.webpage_url, single=True)
        except Exception as error:
            logger.warning("yt-dlp falhou ao abrir %s: %s", track.webpage_url, error)
            raise MusicError(f"Não consegui abrir **{track.title}**.") from error

        if not info or not info.get("url"):
            raise MusicError(f"A fonte não forneceu áudio para **{track.title}**.")
        return str(info["url"])

    async def connect_to_channel(
        self,
        guild: discord.Guild,
        channel: discord.VoiceChannel,
    ) -> Any:
        lock = self.connect_locks.setdefault(guild.id, asyncio.Lock())
        async with lock:
            voice: Any = guild.voice_client
            service = getattr(self.bot, "lavalink_service", None)
            use_lavalink = service is not None and service.connected
            if voice is not None and not (
                isinstance(voice, wavelink.Player)
                if use_lavalink
                else isinstance(voice, discord.VoiceClient)
            ):
                raise MusicError("A conexão de voz deste servidor não é compatível.")
            if voice is None:
                try:
                    if use_lavalink:
                        voice = await channel.connect(cls=wavelink.Player, self_deaf=True)
                    else:
                        voice = await channel.connect(self_deaf=True)
                except (discord.ClientException, discord.Forbidden, asyncio.TimeoutError) as error:
                    raise MusicError(
                        "Não consegui entrar no canal. Confira as permissões Conectar e Falar."
                    ) from error
            elif voice.channel.id != channel.id:
                playing = (
                    voice.playing if isinstance(voice, wavelink.Player) else voice.is_playing()
                )
                paused = voice.paused if isinstance(voice, wavelink.Player) else voice.is_paused()
                if playing or paused:
                    raise MusicError("Já estou tocando em outro canal de voz.")
                await voice.move_to(channel)

        return voice

    @staticmethod
    def _voice_channel_for_user(
        interaction: discord.Interaction,
    ) -> discord.VoiceChannel:
        guild = interaction.guild
        member = interaction.user
        if guild is None or not isinstance(member, discord.Member):
            raise MusicError("Este comando precisa ser usado em um servidor.")
        if member.voice is None or member.voice.channel is None:
            raise MusicError("Entre em um canal de voz primeiro.")
        if not isinstance(member.voice.channel, discord.VoiceChannel):
            raise MusicError("No momento, só aceito canais de voz comuns, não canais Stage.")
        return member.voice.channel

    async def _connect_for_user(self, interaction: discord.Interaction[commands.Bot]) -> Any:
        guild = interaction.guild
        if guild is None:
            raise MusicError("Este comando precisa ser usado em um servidor.")
        channel = self._voice_channel_for_user(interaction)
        settings = await self.guild_settings_store.get(guild.id)
        if settings.voice_channel_id is not None and channel.id != settings.voice_channel_id:
            raise MusicError(
                f"Use o canal de voz <#{settings.voice_channel_id}> configurado pelo administrador."
            )
        return await self.connect_to_channel(guild, channel)

    def get_player(self, guild_id: int, voice: Any) -> GuildPlayer:
        player = self.players.get(guild_id)
        if player is None or player.closed or player.voice is not voice:
            player = GuildPlayer.create(voice)
            self.players[guild_id] = player
        return player

    def get_member_voice_channel(
        self,
        guild: discord.Guild,
        user_id: int,
    ) -> discord.VoiceChannel | None:
        channel_id = self.member_voice_channels.get((guild.id, user_id))
        channel = guild.get_channel(channel_id) if channel_id is not None else None
        if isinstance(channel, discord.VoiceChannel):
            return channel

        voice_state_lookup = getattr(guild, "_voice_state_for", None)
        voice_state = voice_state_lookup(user_id) if callable(voice_state_lookup) else None
        channel = getattr(voice_state, "channel", None)
        if isinstance(channel, discord.VoiceChannel):
            return channel

        member = guild.get_member(user_id)
        channel = member.voice.channel if member is not None and member.voice is not None else None
        return channel if isinstance(channel, discord.VoiceChannel) else None

    @staticmethod
    def is_dj(member: discord.Member, settings: GuildSettings | None = None) -> bool:
        permissions = member.guild_permissions
        if permissions.manage_guild or permissions.administrator:
            return True
        if settings is None:
            return False
        role_ids = {role.id for role in member.roles}
        if settings.dj_role_id is not None and settings.dj_role_id in role_ids:
            return True
        return any(role_id in role_ids for role_id in settings.admin_role_ids)

    async def require_dj(self, member: discord.Member) -> GuildSettings:
        settings = await self.guild_settings_store.get(member.guild.id)
        if not self.is_dj(member, settings):
            raise MusicError(
                "Apenas o cargo de DJ, um cargo administrativo ou quem gerencia o servidor pode fazer isso."
            )
        return settings

    def ensure_skip_permission(
        self,
        member: discord.Member,
        player: GuildPlayer,
        settings: GuildSettings | None = None,
    ) -> None:
        if self.is_dj(member, settings):
            return
        if player.current is None or player.current.requester_id != member.id:
            raise MusicError("Pular a faixa é permitido para quem pediu ou para um DJ/moderador.")

    def start_worker(self, guild_id: int, player: GuildPlayer) -> None:
        if player.task is None or player.task.done():
            player.task = asyncio.create_task(
                self._run_player(guild_id, player),
                name=f"music-player-{guild_id}",
            )
        if player.wake is not None:
            player.wake.set()

    def ensure_player_running(
        self,
        guild_id: int,
        voice: Any,
        text_channel_id: int | None = None,
    ) -> GuildPlayer:
        player = self.get_player(guild_id, voice)
        if text_channel_id is not None:
            player.text_channel_id = text_channel_id
        self.start_worker(guild_id, player)
        return player

    async def enqueue_tracks(
        self,
        guild: discord.Guild,
        channel: discord.VoiceChannel,
        tracks: list[Track],
    ) -> GuildPlayer:
        lock = self.queue_locks.setdefault(guild.id, asyncio.Lock())
        async with lock:
            settings = await self.guild_settings_store.get(guild.id)
            if settings.voice_channel_id is not None and channel.id != settings.voice_channel_id:
                raise MusicError(
                    f"Use o canal de voz <#{settings.voice_channel_id}> configurado pelo administrador."
                )
            existing_player = self.players.get(guild.id)
            if (
                existing_player is not None
                and not existing_player.closed
                and len(existing_player.queue) + len(tracks) > settings.queue_limit
            ):
                raise MusicError(f"A fila aceita no máximo {settings.queue_limit} faixas.")

            voice = await self.connect_to_channel(guild, channel)
            player = self.ensure_player_running(guild.id, voice)
            player.queue_limit = settings.queue_limit
            player.volume = settings.default_volume / 100
            player.loop_mode = cast(Literal["off", "track", "queue"], settings.loop_mode)
            player.autoplay_mode = cast(
                Literal["disabled", "partial", "enabled"], settings.autoplay_mode
            )
            if player.uses_lavalink:
                player.voice.autoplay = getattr(wavelink.AutoPlayMode, settings.autoplay_mode)
            if not getattr(player, "queue_loaded", False):
                persisted = await self.queue_store.load(guild.id)
                player.queue.extend(self._tracks_from_queue_entries(persisted))
                player.queue_loaded = True
            player.enqueue(tracks)
            await self.persist_queue(guild.id, player)
            if player.wake is not None:
                player.wake.set()
            return player

    @staticmethod
    def _tracks_from_queue_entries(entries: list[QueueEntry]) -> list[Track]:
        return [
            Track(
                title=entry.title,
                webpage_url=entry.url,
                duration=entry.duration,
                requester=entry.requester,
                requester_id=entry.requester_id,
                thumbnail=entry.thumbnail,
            )
            for entry in entries
        ]

    async def persist_queue(
        self,
        guild_id: int,
        player: GuildPlayer,
        *,
        include_current: bool = False,
    ) -> None:
        tracks = list(player.queue)
        if include_current and player.current is not None:
            tracks.insert(0, player.current)
        entries = [
            QueueEntry(
                title=track.title,
                url=track.webpage_url,
                duration=track.duration,
                requester=track.requester,
                requester_id=track.requester_id,
                thumbnail=track.thumbnail,
            )
            for track in tracks
        ]
        try:
            await self.queue_store.replace(guild_id, entries)
        except sqlite3.Error:
            logger.exception("Não foi possível persistir a fila do servidor %s.", guild_id)

    async def _run_player(self, guild_id: int, player: GuildPlayer) -> None:
        try:
            while not player.closed:
                if not player.queue:
                    if player.wake is None:
                        return
                    player.wake.clear()
                    try:
                        await asyncio.wait_for(player.wake.wait(), timeout=IDLE_DISCONNECT_SECONDS)
                    except (TimeoutError, asyncio.TimeoutError):
                        if player.queue or player.closed:
                            continue
                        await player.disconnect()
                        return
                    continue

                track = player.queue.popleft()
                await self.persist_queue(guild_id, player)
                player.current = track
                player.skip_requested = False
                playback_error: Exception | None = None
                try:
                    if player.uses_lavalink and track.lavalink_track is not None:
                        player.track_event.clear()
                        player.lavalink_error = None
                        await player.voice.play(
                            track.lavalink_track,
                            volume=round(player.volume * 100),
                            add_history=True,
                        )
                        await self._record_history(guild_id, track)
                        await self.refresh_now_playing(player)
                        playback_error = await self._wait_for_lavalink_track(player)
                    elif player.uses_lavalink:
                        try:
                            results = await wavelink.Playable.search(track.webpage_url)
                            entries = list(getattr(results, "tracks", results))
                            if not entries:
                                raise MusicError("A faixa persistida não está mais disponível.")
                            track = replace(track, lavalink_track=entries[0])
                            player.current = track
                            player.track_event.clear()
                            player.lavalink_error = None
                            await player.voice.play(
                                track.lavalink_track,
                                volume=round(player.volume * 100),
                                add_history=True,
                            )
                            await self._record_history(guild_id, track)
                            await self.refresh_now_playing(player)
                            playback_error = await self._wait_for_lavalink_track(player)
                        except (OSError, RuntimeError, MusicError) as error:
                            playback_error = error
                    else:
                        stream_url = await self._resolve_stream(track)
                        if player.closed or player.skip_requested:
                            player.current = None
                            player.skip_requested = False
                            continue

                        source = discord.PCMVolumeTransformer(
                            discord.FFmpegPCMAudio(
                                stream_url,
                                before_options=FFMPEG_BEFORE_OPTIONS,
                                options=FFMPEG_OPTIONS,
                            ),
                            volume=player.volume,
                        )
                        finished: asyncio.Future[Exception | None] = (
                            asyncio.get_running_loop().create_future()
                        )

                        def finish(
                            error: Exception | None,
                            finished: asyncio.Future[Exception | None] = finished,
                        ) -> None:
                            if not finished.done():
                                finished.set_result(error)

                        def after_playback(
                            error: Exception | None,
                            finished: asyncio.Future[Exception | None] = finished,
                        ) -> None:
                            loop = finished.get_loop()
                            if not loop.is_closed():
                                loop.call_soon_threadsafe(finish, error)

                        player.voice.play(source, after=after_playback)
                        await self._record_history(guild_id, track)
                        await self.refresh_now_playing(player)
                        playback_error = await finished
                except asyncio.CancelledError:
                    raise
                except (discord.ClientException, OSError, RuntimeError, MusicError) as error:
                    playback_error = error

                if playback_error is not None:
                    logger.warning("Erro reproduzindo %s: %s", track.title, playback_error)
                    await self._notify_playback_error(player, track)
                    if not player.is_connected():
                        player.closed = True

                should_repeat = not player.closed and not player.skip_requested
                if should_repeat and playback_error is None:
                    if player.loop_mode == "track":
                        player.queue.appendleft(track)
                    elif player.loop_mode == "queue":
                        player.queue.append(track)

                await self.persist_queue(guild_id, player)

                player.current = None
                player.skip_requested = False
                if not player.queue:
                    await self.refresh_now_playing(player)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Falha inesperada no player do servidor %s.", guild_id)
            await self.persist_queue(guild_id, player, include_current=True)
            await player.disconnect()
        finally:
            if self.players.get(guild_id) is player:
                self.players.pop(guild_id, None)

    async def _wait_for_lavalink_track(self, player: GuildPlayer) -> Exception | None:
        """Aguarda eventos do Lavalink e tolera uma reconexão transitória do nó."""
        deadline = asyncio.get_running_loop().time() + LAVALINK_RECONNECT_GRACE_SECONDS
        while not player.track_event.is_set():
            if player.closed:
                return None
            if player.is_connected() and player.voice.current is None:
                return player.lavalink_error
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return MusicError("A conexão de áudio não voltou a tempo.")
            try:
                await asyncio.wait_for(player.track_event.wait(), timeout=min(remaining, 2.0))
            except (TimeoutError, asyncio.TimeoutError):
                continue
        return player.lavalink_error

    def _player_for_wavelink_voice(self, voice: wavelink.Player) -> GuildPlayer | None:
        return next((player for player in self.players.values() if player.voice is voice), None)

    @commands.Cog.listener()
    async def on_wavelink_track_end(self, payload: wavelink.TrackEndEventPayload) -> None:
        if payload.player is None:
            return
        player = self._player_for_wavelink_voice(payload.player)
        if player is not None:
            player.track_event.set()

    @commands.Cog.listener()
    async def on_wavelink_track_exception(
        self,
        payload: wavelink.TrackExceptionEventPayload,
    ) -> None:
        if payload.player is None:
            return
        player = self._player_for_wavelink_voice(payload.player)
        if player is not None:
            self.playback_errors += 1
            player.lavalink_error = MusicError("O Lavalink encontrou um erro nesta faixa.")
            player.track_event.set()

    @commands.Cog.listener()
    async def on_wavelink_track_stuck(self, payload: wavelink.TrackStuckEventPayload) -> None:
        if payload.player is None:
            return
        player = self._player_for_wavelink_voice(payload.player)
        if player is not None:
            self.playback_errors += 1
            player.lavalink_error = MusicError("O Lavalink ficou preso ao reproduzir esta faixa.")
            player.track_event.set()

    async def _notify_playback_error(self, player: GuildPlayer, track: Track) -> None:
        if player.text_channel_id is None:
            return
        channel = self.bot.get_channel(player.text_channel_id)
        if isinstance(channel, discord.abc.Messageable):
            try:
                await channel.send(
                    f"Não foi possível reproduzir **{discord.utils.escape_markdown(track.title)}**."
                )
            except discord.HTTPException:
                logger.debug("Não foi possível enviar a notificação de erro de áudio.")

    async def _record_history(self, guild_id: int, track: Track) -> None:
        try:
            await self.history_store.record(
                guild_id,
                track.title,
                track.webpage_url,
                track.duration,
                track.requester,
                track.thumbnail,
            )
        except sqlite3.Error:
            logger.exception("Não foi possível salvar o histórico da faixa.")

    async def current_lyrics(self, player: GuildPlayer) -> str:
        if not player.uses_lavalink or player.current is None:
            raise MusicError("As letras precisam do backend Lavalink ativado.")
        track = player.current.lavalink_track
        if track is None or not getattr(track, "encoded", None):
            raise MusicError("A faixa atual não possui dados compatíveis com letras.")
        service = getattr(self.bot, "lavalink_service", None)
        if service is None:
            raise MusicError("O serviço de letras não está disponível.")
        try:
            payload = await service.fetch_lyrics(track.encoded)
        except Exception as error:
            logger.warning("Falha ao buscar letras para %s: %s", player.current.title, error)
            raise MusicError("Não consegui buscar as letras agora.") from error
        if not payload:
            raise MusicError("Não encontrei letras para esta faixa.")

        raw_text = payload.get("text")
        if isinstance(raw_text, str) and raw_text.strip():
            lyrics = raw_text.strip()
        else:
            lines = payload.get("lines")
            lyrics = (
                "\n".join(
                    str(line.get("line", "")).strip()
                    for line in lines
                    if isinstance(line, dict) and str(line.get("line", "")).strip()
                )
                if isinstance(lines, list)
                else ""
            )
        if not lyrics:
            raise MusicError("Não encontrei letras para esta faixa.")
        source = payload.get("sourceName") or payload.get("provider") or "LavaLyrics"
        header = f"**Letras — {discord.utils.escape_markdown(player.current.title)}**\n_Fonte: {source}_\n\n"
        return (header + lyrics)[:1900]

    async def player_for_interaction(
        self,
        interaction: discord.Interaction,
        *,
        require_track: bool = False,
    ) -> GuildPlayer:
        guild = interaction.guild
        member = interaction.user
        if guild is None or not isinstance(member, discord.Member):
            raise MusicError("Este comando precisa ser usado em um servidor.")
        player = self.players.get(guild.id)
        if player is None or player.closed or not player.is_connected():
            raise MusicError("Não há uma sessão de música ativa neste servidor.")
        if member.voice is None or member.voice.channel is None:
            raise MusicError("Entre no canal de voz onde estou para usar esse controle.")
        if member.voice.channel.id != player.voice.channel.id:
            raise MusicError("Você precisa estar no mesmo canal de voz que o bot.")
        if require_track and player.current is None:
            raise MusicError("Não há uma música tocando agora.")
        return player

    @staticmethod
    def _duration(seconds: int | None) -> str:
        if seconds is None:
            return "Ao vivo / duração desconhecida"
        hours, remainder = divmod(seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"

    @staticmethod
    def _track_link(track: Track) -> str:
        title = discord.utils.escape_markdown(track.title).replace("[", "\\[")
        return f"[{title}]({track.webpage_url})"

    @staticmethod
    def now_playing_embed(player: GuildPlayer) -> discord.Embed:
        track = player.current
        if track is None:
            return discord.Embed(
                title="Nada tocando",
                description="A fila está vazia.",
                color=discord.Color.from_rgb(36, 156, 125),
            )
        embed = discord.Embed(
            title="Tocando agora",
            description=f"[{discord.utils.escape_markdown(track.title)}]({track.webpage_url})",
            color=discord.Color.from_rgb(36, 156, 125),
        )
        embed.add_field(name="Duração", value=Music._duration(track.duration))
        embed.add_field(name="Solicitada por", value=discord.utils.escape_markdown(track.requester))
        embed.add_field(name="Volume", value=f"{round(player.volume * 100)}%")
        embed.add_field(name="Repetição", value=player.loop_mode)
        if track.thumbnail:
            embed.set_thumbnail(url=track.thumbnail)
        return embed

    async def refresh_now_playing(self, player: GuildPlayer) -> None:
        message = player.now_playing_message
        if message is None:
            return
        try:
            await message.edit(
                embed=self.now_playing_embed(player),
                view=player.now_playing_view,
            )
        except discord.HTTPException:
            player.now_playing_message = None
            player.now_playing_view = None

    @app_commands.command(name="play", description="Busca uma música ou adiciona um link à fila.")
    @app_commands.describe(query="Nome da música ou link de uma fonte compatível")
    async def play(
        self,
        interaction: discord.Interaction[commands.Bot],
        query: app_commands.Range[str, 1, 300],
    ) -> None:
        try:
            self.validate_query(query)
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return

        await interaction.response.defer(thinking=True)
        try:
            channel = self._voice_channel_for_user(interaction)
            tracks = await self.find_tracks(query.strip(), interaction.user)
            guild_id = interaction.guild_id
            guild = interaction.guild
            if guild_id is None or guild is None:
                raise MusicError("Este comando precisa ser usado em um servidor.")
            player = await self.enqueue_tracks(guild, channel, tracks)
            player.text_channel_id = interaction.channel_id
            await self.award_request_xp(
                guild_id,
                interaction.user.id,
                interaction.user.display_name,
            )
            if player.current is None and len(tracks) == 1:
                message = f"Adicionada à fila: {self._track_link(tracks[0])}"
            else:
                message = f"Adicionadas **{len(tracks)}** faixas à fila."
            await interaction.followup.send(message)
        except MusicError as error:
            await interaction.followup.send(str(error), ephemeral=True)
        except Exception:
            logger.exception("Erro ao processar /music play.")
            await interaction.followup.send(
                "Não consegui iniciar a reprodução. Confira se o FFmpeg está instalado e no PATH.",
                ephemeral=True,
            )

    @play.autocomplete("query")
    async def play_query_autocomplete(
        self,
        interaction: discord.Interaction[commands.Bot],
        current: str,
    ) -> list[app_commands.Choice[str]]:
        if interaction.guild_id is None:
            return []
        suggestions = await self.play_suggestions(interaction.guild_id, interaction.user, current)
        return [app_commands.Choice(name=value, value=value) for value in suggestions]

    @app_commands.command(name="join", description="Entra no seu canal de voz.")
    async def join(self, interaction: discord.Interaction[commands.Bot]) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            voice = await self._connect_for_user(interaction)
            guild_id = interaction.guild_id
            if guild_id is None:
                raise MusicError("Este comando precisa ser usado em um servidor.")
            self.ensure_player_running(guild_id, voice, interaction.channel_id)
            await interaction.followup.send(f"Conectado em **{voice.channel}**.")
        except MusicError as error:
            await interaction.followup.send(str(error), ephemeral=True)

    @app_commands.command(name="pause", description="Pausa a música atual.")
    async def pause(self, interaction: discord.Interaction[commands.Bot]) -> None:
        try:
            player = await self.player_for_interaction(interaction, require_track=True)
            await player.pause_async()
            await interaction.response.send_message("Reprodução pausada.", ephemeral=True)
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @app_commands.command(name="resume", description="Retoma a música pausada.")
    async def resume(self, interaction: discord.Interaction[commands.Bot]) -> None:
        try:
            player = await self.player_for_interaction(interaction, require_track=True)
            await player.resume_async()
            await interaction.response.send_message("Reprodução retomada.", ephemeral=True)
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @app_commands.command(name="skip", description="Pula para a próxima música.")
    async def skip(self, interaction: discord.Interaction[commands.Bot]) -> None:
        try:
            player = await self.player_for_interaction(interaction, require_track=True)
            member = interaction.user
            if not isinstance(member, discord.Member):
                raise MusicError("Não foi possível validar seu membro no servidor.")
            settings = await self.guild_settings_store.get(interaction.guild_id or 0)
            self.ensure_skip_permission(member, player, settings)
            await player.skip_async()
            await interaction.response.send_message("Música pulada.", ephemeral=True)
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @app_commands.command(name="stop", description="Interrompe a música e limpa a fila.")
    async def stop(self, interaction: discord.Interaction[commands.Bot]) -> None:
        try:
            player = await self.player_for_interaction(interaction)
            member = interaction.user
            settings = await self.guild_settings_store.get(interaction.guild_id or 0)
            if not isinstance(member, discord.Member) or not self.is_dj(member, settings):
                raise MusicError("Apenas o DJ ou um moderador pode interromper a música.")
            removed = await player.stop_async()
            if interaction.guild_id is not None:
                await self.persist_queue(interaction.guild_id, player)
            await interaction.response.send_message(
                f"Reprodução interrompida; {removed} faixas removidas da fila.",
                ephemeral=True,
            )
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @app_commands.command(name="leave", description="Limpa a fila e sai do canal de voz.")
    async def leave(self, interaction: discord.Interaction[commands.Bot]) -> None:
        try:
            guild = interaction.guild
            member = interaction.user
            if guild is None or not isinstance(member, discord.Member):
                raise MusicError("Este comando precisa ser usado em um servidor.")
            settings = await self.guild_settings_store.get(guild.id)
            if not self.is_dj(member, settings):
                raise MusicError("Apenas o DJ ou um moderador pode desconectar o bot.")
            player = self.players.get(guild.id)
            voice = guild.voice_client
            if player is not None and not player.closed and player.is_connected():
                player = await self.player_for_interaction(interaction)
                voice = player.voice
            elif isinstance(voice, (discord.VoiceClient, wavelink.Player)):
                if member.voice is None or member.voice.channel is None:
                    raise MusicError("Entre no canal de voz do bot para desconectá-lo.")
                if member.voice.channel.id != voice.channel.id:
                    raise MusicError("Você precisa estar no mesmo canal de voz que o bot.")
                player = None
            else:
                raise MusicError("Não há uma sessão de música ativa neste servidor.")

            await interaction.response.defer(ephemeral=True, thinking=True)
            if player is not None:
                await player.disconnect()
                await self.persist_queue(guild.id, player)
                if player.task is not None and player.task is not asyncio.current_task():
                    try:
                        await asyncio.wait_for(player.task, timeout=5)
                    except (TimeoutError, asyncio.TimeoutError, asyncio.CancelledError):
                        player.task.cancel()
                self.players.pop(guild.id, None)
            elif isinstance(voice, wavelink.Player) and voice.connected:
                await voice.disconnect()
            elif isinstance(voice, discord.VoiceClient) and voice.is_connected():
                await voice.disconnect(force=True)
            await interaction.followup.send("Fila limpa e conexão encerrada.")
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @app_commands.command(name="queue", description="Mostra as próximas músicas da fila.")
    @app_commands.describe(page="Página da fila")
    async def queue(
        self,
        interaction: discord.Interaction[commands.Bot],
        page: app_commands.Range[int, 1, 10] = 1,
    ) -> None:
        try:
            player = await self.player_for_interaction(interaction)
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return

        page_size = 10
        tracks = list(player.queue)
        pages = max(1, (len(tracks) + page_size - 1) // page_size)
        if page > pages:
            await interaction.response.send_message(
                f"A fila tem {len(tracks)} faixas e {pages} página(s).",
                ephemeral=True,
            )
            return

        start = (page - 1) * page_size
        visible = tracks[start : start + page_size]
        embed = discord.Embed(
            title="Fila de reprodução",
            color=discord.Color.from_rgb(36, 156, 125),
        )
        if player.current is not None:
            embed.add_field(
                name="Tocando agora",
                value=f"{self._track_link(player.current)} · {self._duration(player.current.duration)}",
                inline=False,
            )
        if visible:
            lines = [
                f"`{start + index + 1:02}` {self._track_link(track)} · {self._duration(track.duration)}"
                for index, track in enumerate(visible)
            ]
            embed.add_field(name="Próximas", value="\n".join(lines), inline=False)
        else:
            embed.description = "A fila está vazia."
        embed.set_footer(text=f"{len(tracks)} faixa(s) na fila · página {page}/{pages}")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="nowplaying", description="Exibe a música atual e os controles.")
    async def nowplaying(self, interaction: discord.Interaction[commands.Bot]) -> None:
        try:
            player = await self.player_for_interaction(interaction, require_track=True)
            view = PlaybackControls(self, player)
            await interaction.response.send_message(
                embed=self.now_playing_embed(player),
                view=view,
            )
            view.message = await interaction.original_response()
            player.now_playing_message = view.message
            player.now_playing_view = view
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @app_commands.command(name="status", description="Mostra o estado do player neste servidor.")
    async def status(self, interaction: discord.Interaction[commands.Bot]) -> None:
        try:
            player = await self.player_for_interaction(interaction)
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return

        if player.is_playing():
            state = "Tocando"
            state_emoji = "▶️"
        elif player.is_paused():
            state = "Pausado"
            state_emoji = "⏸️"
        else:
            state = "Aguardando próxima faixa"
            state_emoji = "⏳"

        embed = discord.Embed(
            title="Status do player",
            color=discord.Color.from_rgb(36, 156, 125),
        )
        embed.add_field(name="Estado", value=f"{state_emoji} {state}", inline=True)
        embed.add_field(name="Canal", value=player.voice.channel.name, inline=True)
        embed.add_field(name="Fila", value=f"{len(player.queue)} faixa(s)", inline=True)
        embed.add_field(name="Volume", value=f"{round(player.volume * 100)}%", inline=True)
        embed.add_field(name="Repetição", value=player.loop_mode, inline=True)
        embed.add_field(name="Autoplay", value=player.autoplay_mode, inline=True)
        embed.add_field(
            name="Backend",
            value="Lavalink" if player.uses_lavalink else "FFmpeg",
            inline=True,
        )
        if player.uses_lavalink:
            service = getattr(self.bot, "lavalink_service", None)
            node_state = "online" if getattr(service, "connected", False) else "offline"
            embed.add_field(name="Nó de áudio", value=node_state, inline=True)
        if player.current is not None:
            embed.add_field(
                name="Faixa atual",
                value=self._track_link(player.current),
                inline=False,
            )
        embed.set_footer(text="Use /music queue para ver as próximas faixas.")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="volume", description="Ajusta o volume entre 5% e 100%.")
    @app_commands.describe(level="Volume desejado")
    async def volume(
        self,
        interaction: discord.Interaction[commands.Bot],
        level: app_commands.Range[int, 5, 100],
    ) -> None:
        try:
            player = await self.player_for_interaction(interaction)
            await player.set_volume_async(level)
            await interaction.response.send_message(f"Volume ajustado para **{level}%**.")
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @app_commands.command(
        name="seek", description="Avança ou volta para uma posição da faixa atual."
    )
    @app_commands.describe(position_seconds="Posição desejada em segundos")
    async def seek(
        self,
        interaction: discord.Interaction[commands.Bot],
        position_seconds: app_commands.Range[int, 0, 86400],
    ) -> None:
        try:
            player = await self.player_for_interaction(interaction, require_track=True)
            await player.seek_async(position_seconds)
            await interaction.response.send_message(
                f"Reprodução movida para **{position_seconds}s**.", ephemeral=True
            )
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @app_commands.command(name="autoplay", description="Ativa ou desativa a reprodução automática.")
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="Desativado", value="disabled"),
            app_commands.Choice(name="Próxima faixa", value="partial"),
            app_commands.Choice(name="Recomendações", value="enabled"),
        ]
    )
    async def autoplay(
        self,
        interaction: discord.Interaction[commands.Bot],
        mode: app_commands.Choice[str],
    ) -> None:
        try:
            player = await self.player_for_interaction(interaction)
            if not player.uses_lavalink:
                raise MusicError("O autoplay precisa do backend Lavalink ativado.")
            player.voice.autoplay = getattr(wavelink.AutoPlayMode, mode.value)
            player.autoplay_mode = cast(Literal["disabled", "partial", "enabled"], mode.value)
            await interaction.response.send_message(f"Autoplay: **{mode.name}**.", ephemeral=True)
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @app_commands.command(name="filter", description="Aplica um efeito de áudio à reprodução.")
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="Desativado", value="off"),
            app_commands.Choice(name="Nightcore", value="nightcore"),
            app_commands.Choice(name="Vaporwave", value="vaporwave"),
            app_commands.Choice(name="Bass boost", value="bassboost"),
            app_commands.Choice(name="Karaoke", value="karaoke"),
        ]
    )
    async def filter(
        self,
        interaction: discord.Interaction[commands.Bot],
        mode: app_commands.Choice[str],
    ) -> None:
        try:
            player = await self.player_for_interaction(interaction)
            await player.set_filter_async(mode.value)
            await interaction.response.send_message(
                f"Filtro de áudio: **{mode.name}**.", ephemeral=True
            )
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @app_commands.command(name="loop", description="Define o modo de repetição da fila.")
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="Desativado", value="off"),
            app_commands.Choice(name="Música atual", value="track"),
            app_commands.Choice(name="Fila inteira", value="queue"),
        ]
    )
    async def loop(
        self,
        interaction: discord.Interaction[commands.Bot],
        mode: app_commands.Choice[str],
    ) -> None:
        try:
            player = await self.player_for_interaction(interaction)
            player.set_loop_mode(cast(Literal["off", "track", "queue"], mode.value))
            if interaction.guild_id is not None:
                await self.persist_queue(interaction.guild_id, player)
            await interaction.response.send_message(f"Repetição: **{mode.name}**.")
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @app_commands.command(name="shuffle", description="Embaralha as músicas que ainda não tocaram.")
    async def shuffle(self, interaction: discord.Interaction[commands.Bot]) -> None:
        try:
            player = await self.player_for_interaction(interaction)
            player.shuffle_queue()
            if interaction.guild_id is not None:
                await self.persist_queue(interaction.guild_id, player)
            await interaction.response.send_message("Fila embaralhada.")
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @app_commands.command(name="remove", description="Remove uma posição da fila.")
    @app_commands.describe(position="Posição da música na fila, começando em 1")
    async def remove(
        self,
        interaction: discord.Interaction[commands.Bot],
        position: app_commands.Range[int, 1, MAX_QUEUE_SIZE],
    ) -> None:
        try:
            player = await self.player_for_interaction(interaction)
            removed = player.remove_from_queue(position)
            if interaction.guild_id is not None:
                await self.persist_queue(interaction.guild_id, player)
            await interaction.response.send_message(
                f"Removida da fila: {self._track_link(removed)}"
            )
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @app_commands.command(
        name="clear", description="Remove todas as músicas que ainda não tocaram."
    )
    async def clear(self, interaction: discord.Interaction[commands.Bot]) -> None:
        try:
            player = await self.player_for_interaction(interaction)
            member = interaction.user
            settings = await self.guild_settings_store.get(interaction.guild_id or 0)
            if not isinstance(member, discord.Member) or not self.is_dj(member, settings):
                raise MusicError("Apenas o DJ ou um moderador pode limpar a fila.")
            removed = player.clear_queue()
            if interaction.guild_id is not None:
                await self.persist_queue(interaction.guild_id, player)
            await interaction.response.send_message(f"{removed} faixa(s) removida(s) da fila.")
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @app_commands.command(name="saveplaylist", description="Salva a fila atual como uma playlist.")
    @app_commands.describe(name="Nome da playlist")
    async def saveplaylist(
        self,
        interaction: discord.Interaction[commands.Bot],
        name: app_commands.Range[str, 1, 50],
    ) -> None:
        try:
            player = await self.player_for_interaction(interaction)
            tracks = [
                PlaylistTrack(track.title, track.webpage_url, track.duration, track.thumbnail)
                for track in player.queue
            ]
            if not tracks:
                raise MusicError("Adicione faixas à fila antes de salvar uma playlist.")
            if interaction.guild_id is None:
                raise MusicError("Este comando precisa ser usado em um servidor.")
            await interaction.response.defer(ephemeral=True, thinking=True)
            await self.playlists_store.save(interaction.guild_id, interaction.user.id, name, tracks)
            await interaction.followup.send(
                f"Playlist **{name}** salva com **{len(tracks)}** faixas.", ephemeral=True
            )
        except (MusicError, ValueError) as error:
            if interaction.response.is_done():
                await interaction.followup.send(str(error), ephemeral=True)
            else:
                await interaction.response.send_message(str(error), ephemeral=True)

    @app_commands.command(
        name="playlists", description="Lista suas playlists salvas neste servidor."
    )
    async def playlists(self, interaction: discord.Interaction[commands.Bot]) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message(
                "Use este comando dentro de um servidor.", ephemeral=True
            )
            return
        entries = await self.playlists_store.list(interaction.guild_id, interaction.user.id)
        if not entries:
            await interaction.response.send_message(
                "Você ainda não tem playlists neste servidor.", ephemeral=True
            )
            return
        description = "\n".join(
            f"`{index:02}` **{entry.name}** · {entry.track_count} faixa(s)"
            for index, entry in enumerate(entries, start=1)
        )
        await interaction.response.send_message(
            embed=discord.Embed(
                title=f"Playlists de {interaction.user.display_name}",
                description=description,
                color=discord.Color.from_rgb(217, 244, 91),
            ),
            ephemeral=True,
        )

    @app_commands.command(name="loadplaylist", description="Carrega uma playlist na fila.")
    @app_commands.describe(name="Nome exato da playlist")
    async def loadplaylist(
        self,
        interaction: discord.Interaction[commands.Bot],
        name: app_commands.Range[str, 1, 50],
    ) -> None:
        try:
            guild = interaction.guild
            if guild is None or interaction.guild_id is None:
                raise MusicError("Este comando precisa ser usado em um servidor.")
            channel = self._voice_channel_for_user(interaction)
            await interaction.response.defer(thinking=True)
            entries = await self.playlists_store.get(
                interaction.guild_id, interaction.user.id, name
            )
            if not entries:
                raise MusicError("Essa playlist não existe ou está vazia.")
            tracks: list[Track] = []
            for entry in entries[:MAX_PLAYLIST_SIZE]:
                resolved = await self.find_tracks(entry.url, interaction.user)
                if resolved:
                    tracks.append(resolved[0])
            if not tracks:
                raise MusicError("Não foi possível resolver as faixas dessa playlist.")
            await self.enqueue_tracks(guild, channel, tracks)
            await interaction.followup.send(
                f"Playlist **{name}** carregada com **{len(tracks)}** faixa(s)."
            )
        except MusicError as error:
            if interaction.response.is_done():
                await interaction.followup.send(str(error), ephemeral=True)
            else:
                await interaction.response.send_message(str(error), ephemeral=True)

    @loadplaylist.autocomplete("name")
    async def loadplaylist_name_autocomplete(
        self,
        interaction: discord.Interaction[commands.Bot],
        current: str,
    ) -> list[app_commands.Choice[str]]:
        if interaction.guild_id is None:
            return []
        entries = await self.playlists_store.list(interaction.guild_id, interaction.user.id)
        term = current.casefold().strip()
        return [
            app_commands.Choice(name=entry.name[:100], value=entry.name[:50])
            for entry in entries
            if term in entry.name.casefold()
        ][:25]

    @app_commands.command(
        name="favorite", description="Adiciona ou remove a faixa atual dos favoritos."
    )
    @app_commands.describe(favorite_title="Selecione um favorito para removê-lo")
    async def favorite(
        self,
        interaction: discord.Interaction[commands.Bot],
        favorite_title: str | None = None,
    ) -> None:
        try:
            if interaction.guild_id is None:
                raise MusicError("Este comando precisa ser usado em um servidor.")
            await interaction.response.defer(ephemeral=True, thinking=True)
            if favorite_title is not None:
                entries = await self.favorites_store.list(
                    interaction.guild_id, interaction.user.id
                )
                favorite = next((item for item in entries if item.title == favorite_title), None)
                if favorite is None:
                    raise MusicError("Esse favorito não existe mais.")
                await self.favorites_store.toggle(
                    interaction.guild_id,
                    interaction.user.id,
                    favorite.title,
                    favorite.url,
                    favorite.duration,
                )
                await interaction.followup.send("Faixa removida dos favoritos.", ephemeral=True)
                return
            player = self.players.get(interaction.guild_id)
            if player is not None and player.current is not None:
                player = await self.player_for_interaction(interaction, require_track=True)
                assert player.current is not None
                added = await self.favorites_store.toggle(
                    interaction.guild_id,
                    interaction.user.id,
                    player.current.title,
                    player.current.webpage_url,
                    player.current.duration,
                )
                message = (
                    "Faixa adicionada aos favoritos." if added else "Faixa removida dos favoritos."
                )
                await interaction.followup.send(message, ephemeral=True)
                return

            entries = await self.favorites_store.list(interaction.guild_id, interaction.user.id)
            if not entries:
                await interaction.followup.send(
                    "Não há faixa tocando e você ainda não tem favoritos neste servidor.",
                    ephemeral=True,
                )
                return
            lines = [
                f"`{index:02}` [{discord.utils.escape_markdown(entry.title)}]({entry.url})"
                for index, entry in enumerate(entries, start=1)
            ]
            await interaction.followup.send(
                embed=discord.Embed(
                    title=f"Favoritos de {interaction.user.display_name}",
                    description="\n".join(lines),
                    color=discord.Color.from_rgb(217, 244, 91),
                ),
                ephemeral=True,
            )
        except MusicError as error:
            if interaction.response.is_done():
                await interaction.followup.send(str(error), ephemeral=True)
            else:
                await interaction.response.send_message(str(error), ephemeral=True)

    @favorite.autocomplete("favorite_title")
    async def favorite_title_autocomplete(
        self,
        interaction: discord.Interaction[commands.Bot],
        current: str,
    ) -> list[app_commands.Choice[str]]:
        if interaction.guild_id is None:
            return []
        entries = await self.favorites_store.list(interaction.guild_id, interaction.user.id)
        term = current.casefold().strip()
        return [
            app_commands.Choice(name=entry.title[:100], value=entry.title[:100])
            for entry in entries
            if term in entry.title.casefold()
        ][:25]

    @app_commands.command(name="rank", description="Mostra seu nível e XP de música no servidor.")
    @app_commands.describe(member="Veja o nível de outra pessoa")
    async def rank(
        self,
        interaction: discord.Interaction[commands.Bot],
        member: discord.Member | None = None,
    ) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message(
                "Use este comando dentro de um servidor.",
                ephemeral=True,
            )
            return
        settings = await self.guild_settings_store.get(interaction.guild_id)
        if not settings.ranking_enabled:
            await interaction.response.send_message(
                "O ranking está desativado neste servidor.", ephemeral=True
            )
            return

        target = member or interaction.user
        profile = await self.xp_store.get_profile(interaction.guild_id, target.id)
        progress_bar = "█" * (profile.progress_percent // 10) + "░" * (
            10 - profile.progress_percent // 10
        )
        embed = discord.Embed(
            title=f"Nível de música · {target.display_name}",
            description=(
                f"**Nível {profile.level}** · posição **#{profile.rank}**\n"
                f"{progress_bar} **{profile.progress_percent}%**\n"
                f"{profile.level_xp}/{profile.next_level_xp} XP para o próximo nível"
            ),
            color=discord.Color.from_rgb(217, 244, 91),
        )
        embed.add_field(name="XP total", value=f"{profile.xp:,}", inline=True)
        await interaction.response.send_message(embed=embed, ephemeral=member is not None)

    @app_commands.command(
        name="leaderboard", description="Mostra o ranking de XP de música do servidor."
    )
    async def leaderboard(self, interaction: discord.Interaction[commands.Bot]) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Use este comando dentro de um servidor.",
                ephemeral=True,
            )
            return
        settings = await self.guild_settings_store.get(interaction.guild.id)
        if not settings.ranking_enabled:
            await interaction.response.send_message(
                "O ranking está desativado neste servidor.", ephemeral=True
            )
            return

        rankings = await self.xp_store.get_leaderboard(interaction.guild.id, limit=10)
        if not rankings:
            await interaction.response.send_message(
                "O ranking ainda está vazio. Peça uma música ou fique ouvindo para ganhar XP.",
                ephemeral=True,
            )
            return

        lines: list[str] = []
        for position, (user_id, profile) in enumerate(rankings, start=1):
            member = interaction.guild.get_member(user_id)
            display_name = profile.display_name or ""
            if member is not None:
                display_name = member.display_name
            elif not display_name:
                try:
                    member = await interaction.guild.fetch_member(user_id)
                    display_name = member.display_name
                except discord.HTTPException:
                    display_name = f"<@{user_id}>"
            display_name = discord.utils.escape_markdown(display_name)
            lines.append(
                f"`#{position:02}` {display_name} · nível **{profile.level}** · {profile.xp:,} XP"
            )

        embed = discord.Embed(
            title=f"Ranking de música · {interaction.guild.name}",
            description="\n".join(lines),
            color=discord.Color.from_rgb(217, 244, 91),
        )
        await interaction.response.send_message(embed=embed)

    async def cog_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        logger.error("Erro em comando de música: %s", error, exc_info=error)
        message = "O comando falhou. Tente novamente em instantes."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        key = (member.guild.id, member.id)
        if after.channel is None:
            self.member_voice_channels.pop(key, None)
        else:
            self.member_voice_channels[key] = after.channel.id

        if self.bot.user is None:
            return

        player = self.players.get(member.guild.id)
        if player is None:
            return

        if member.id == self.bot.user.id:
            if after.channel is not None:
                return
            self.players.pop(member.guild.id, None)
            await self.persist_queue(member.guild.id, player, include_current=True)
            await player.disconnect()
            return

        if (
            player.closed
            or not player.is_connected()
            or before.channel is None
            or before.channel.id != player.voice.channel.id
            or (after.channel is not None and after.channel.id == before.channel.id)
        ):
            return

        remaining_members = [
            voice_member
            for voice_member in before.channel.members
            if not voice_member.bot and voice_member.id != member.id
        ]
        if not remaining_members:
            self.players.pop(member.guild.id, None)
            await self.persist_queue(member.guild.id, player, include_current=True)
            await player.disconnect()

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild) -> None:
        player = self.players.pop(guild.id, None)
        if player is None:
            return
        player.closed = True
        await self.persist_queue(guild.id, player, include_current=True)
        task = player.task
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await player.disconnect()

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        player = self.players.get(channel.guild.id)
        if player is None or player.voice.channel.id != channel.id:
            return
        self.players.pop(channel.guild.id, None)
        player.closed = True
        await self.persist_queue(channel.guild.id, player, include_current=True)
        task = player.task
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await player.disconnect()

    async def cog_unload(self) -> None:
        if self.xp_task is not None:
            self.xp_task.cancel()
            await asyncio.gather(self.xp_task, return_exceptions=True)
        players = list(self.players.items())
        self.players.clear()
        player_tasks: list[asyncio.Task[None]] = []
        for guild_id, player in players:
            await self.persist_queue(guild_id, player)
            await player.disconnect()
            if player.task is not None and player.task is not asyncio.current_task():
                player.task.cancel()
                player_tasks.append(player.task)
        if player_tasks:
            await asyncio.gather(*player_tasks, return_exceptions=True)


async def _configured_channel_check(interaction: discord.Interaction[commands.Bot]) -> bool:
    guild = interaction.guild
    music = interaction.client.get_cog("Music")
    if guild is None or not isinstance(music, Music):
        return False
    settings = await music.guild_settings_store.get(guild.id)
    if settings.command_channel_id is not None and interaction.channel_id != settings.command_channel_id:
        if not interaction.response.is_done():
            await interaction.response.send_message(
                f"Use os comandos no canal <#{settings.command_channel_id}>.", ephemeral=True
            )
        return False
    return True


class PlayAndSyncCommands(commands.Cog):
    """Atalhos de topo que mantêm os comandos /music compatíveis."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        play_command = next(
            (command for command in self.__cog_app_commands__ if command.name == "play"), None
        )
        if play_command is not None:
            cast(Any, play_command).checks.append(_configured_channel_check)

    @staticmethod
    async def _owner_check(interaction: discord.Interaction[commands.Bot]) -> bool:
        return await interaction.client.is_owner(interaction.user)

    @app_commands.command(name="play", description="Busca uma música e adiciona à fila.")
    @app_commands.guild_only()
    @app_commands.describe(query="Nome da música ou link de uma fonte compatível")
    async def play(
        self,
        interaction: discord.Interaction[commands.Bot],
        query: app_commands.Range[str, 1, 300],
    ) -> None:
        music = self.bot.get_cog("Music")
        if not isinstance(music, Music):
            await interaction.response.send_message("O player ainda não está pronto.", ephemeral=True)
            return
        await cast(Any, Music.play.callback)(music, interaction, query)

    @play.autocomplete("query")
    async def play_autocomplete(
        self,
        interaction: discord.Interaction[commands.Bot],
        current: str,
    ) -> list[app_commands.Choice[str]]:
        music = self.bot.get_cog("Music")
        if not isinstance(music, Music) or interaction.guild_id is None:
            return []
        values = await music.play_suggestions(interaction.guild_id, interaction.user, current)
        return [app_commands.Choice(name=value, value=value) for value in values]

    @app_commands.command(name="sync-commands", description="Força a sincronização dos comandos.")
    @app_commands.check(_owner_check)
    async def sync_commands(self, interaction: discord.Interaction[commands.Bot]) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            count, changed = await cast(Any, self.bot).sync_application_commands(force=True)
            await interaction.followup.send(
                f"{count} comando(s) sincronizado(s)" if changed else "Os comandos já estão atuais.",
                ephemeral=True,
            )
        except Exception:
            logger.exception("Falha ao forçar sincronização de comandos.")
            await interaction.followup.send("Não foi possível sincronizar os comandos.", ephemeral=True)


class QueueCommands(commands.GroupCog, group_name="queue", group_description="Gerencie a fila"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        for command in self.__cog_app_commands__:
            command.guild_only = True
            cast(Any, command).checks.append(_configured_channel_check)

    def _music(self, interaction: discord.Interaction[commands.Bot]) -> Music | None:
        music = self.bot.get_cog("Music")
        return music if isinstance(music, Music) else None

    @app_commands.command(name="view", description="Mostra as próximas músicas da fila.")
    async def view(
        self,
        interaction: discord.Interaction[commands.Bot],
        page: app_commands.Range[int, 1, 10] = 1,
    ) -> None:
        music = self._music(interaction)
        if music is None:
            await interaction.response.send_message("O player ainda não está pronto.", ephemeral=True)
            return
        await cast(Any, Music.queue.callback)(music, interaction, page)

    @app_commands.command(name="shuffle", description="Embaralha as faixas que aguardam.")
    async def shuffle(self, interaction: discord.Interaction[commands.Bot]) -> None:
        music = self._music(interaction)
        if music is None:
            await interaction.response.send_message("O player ainda não está pronto.", ephemeral=True)
            return
        await cast(Any, Music.shuffle.callback)(music, interaction)

    @app_commands.command(name="clear", description="Limpa a fila; exige DJ ou administrador.")
    async def clear(self, interaction: discord.Interaction[commands.Bot]) -> None:
        music = self._music(interaction)
        if music is None:
            await interaction.response.send_message("O player ainda não está pronto.", ephemeral=True)
            return
        await cast(Any, Music.clear.callback)(music, interaction)


class PlaylistCommands(
    commands.GroupCog, group_name="playlist", group_description="Gerencie suas playlists"
):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        for command in self.__cog_app_commands__:
            command.guild_only = True
            cast(Any, command).checks.append(_configured_channel_check)

    def _music(self) -> Music | None:
        music = self.bot.get_cog("Music")
        return music if isinstance(music, Music) else None

    @app_commands.command(name="save", description="Salva a fila atual como uma playlist.")
    async def save(
        self,
        interaction: discord.Interaction[commands.Bot],
        name: app_commands.Range[str, 1, 50],
    ) -> None:
        music = self._music()
        if music is None:
            await interaction.response.send_message("O player ainda não está pronto.", ephemeral=True)
            return
        await cast(Any, Music.saveplaylist.callback)(music, interaction, name)

    @app_commands.command(name="list", description="Lista suas playlists salvas.")
    async def list_playlists(self, interaction: discord.Interaction[commands.Bot]) -> None:
        music = self._music()
        if music is None:
            await interaction.response.send_message("O player ainda não está pronto.", ephemeral=True)
            return
        await cast(Any, Music.playlists.callback)(music, interaction)

    @app_commands.command(name="load", description="Carrega uma playlist na fila.")
    async def load(
        self,
        interaction: discord.Interaction[commands.Bot],
        name: app_commands.Range[str, 1, 50],
    ) -> None:
        music = self._music()
        if music is None:
            await interaction.response.send_message("O player ainda não está pronto.", ephemeral=True)
            return
        await cast(Any, Music.loadplaylist.callback)(music, interaction, name)

    @load.autocomplete("name")
    async def load_autocomplete(
        self,
        interaction: discord.Interaction[commands.Bot],
        current: str,
    ) -> list[app_commands.Choice[str]]:
        music = self._music()
        if music is None:
            return []
        return await cast(Any, music.loadplaylist_name_autocomplete)(interaction, current)

    @app_commands.command(name="favorite", description="Gerencie a faixa atual e seus favoritos.")
    async def favorite(
        self,
        interaction: discord.Interaction[commands.Bot],
        favorite_title: str | None = None,
    ) -> None:
        music = self._music()
        if music is None:
            await interaction.response.send_message("O player ainda não está pronto.", ephemeral=True)
            return
        await cast(Any, Music.favorite.callback)(music, interaction, favorite_title)

    @favorite.autocomplete("favorite_title")
    async def favorite_autocomplete(
        self,
        interaction: discord.Interaction[commands.Bot],
        current: str,
    ) -> list[app_commands.Choice[str]]:
        music = self._music()
        if music is None:
            return []
        return await cast(Any, music.favorite_title_autocomplete)(interaction, current)


class MusicAdminCommands(
    commands.GroupCog,
    group_name="music-admin",
    group_description="Configurações administrativas do servidor",
):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        for command in self.__cog_app_commands__:
            cast(Any, command).checks.append(_configured_channel_check)

    @staticmethod
    async def _deny(interaction: discord.Interaction[commands.Bot], message: str) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)

    async def _authorize(
        self, interaction: discord.Interaction[commands.Bot]
    ) -> tuple[Music, GuildSettings] | None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await self._deny(interaction, "Use este comando em um servidor.")
            return None
        music = self.bot.get_cog("Music")
        if not isinstance(music, Music):
            await self._deny(interaction, "O player ainda não está pronto.")
            return None
        configured = await music.guild_settings_store.get(interaction.guild.id)
        roles = {role.id for role in interaction.user.roles}
        if not (
            interaction.user.id == interaction.guild.owner_id
            or interaction.user.guild_permissions.administrator
            or roles.intersection(configured.admin_role_ids)
        ):
            await self._deny(interaction, "Apenas administradores podem usar este comando.")
            return None
        return music, configured

    @app_commands.command(name="settings", description="Exibe as configurações deste servidor.")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def settings(self, interaction: discord.Interaction[commands.Bot]) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        access = await self._authorize(interaction)
        if access is None:
            return
        _music, configured = access
        lines = [f"`{key}`: `{value}`" for key, value in configured.to_dict().items() if key != "guild_id"]
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @app_commands.command(name="set", description="Altera uma configuração permitida do servidor.")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.choices(
        setting=[
            app_commands.Choice(name="Limite da fila", value="queue_limit"),
            app_commands.Choice(name="Volume padrão", value="default_volume"),
            app_commands.Choice(name="Idioma", value="locale"),
            app_commands.Choice(name="XP", value="xp_enabled"),
            app_commands.Choice(name="Ranking", value="ranking_enabled"),
            app_commands.Choice(name="Cargo DJ", value="dj_role_id"),
            app_commands.Choice(name="Cargo(s) admin", value="admin_role_ids"),
            app_commands.Choice(name="Canal de comandos", value="command_channel_id"),
            app_commands.Choice(name="Canal de voz", value="voice_channel_id"),
            app_commands.Choice(name="Canal de logs", value="log_channel_id"),
            app_commands.Choice(name="Painel habilitado", value="panel_enabled"),
            app_commands.Choice(name="Sempre conectado", value="always_on"),
        ]
    )
    async def set_setting(
        self,
        interaction: discord.Interaction[commands.Bot],
        setting: str,
        value: app_commands.Range[str, 1, 100],
    ) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        access = await self._authorize(interaction)
        if access is None:
            return
        music, _configured = access
        try:
            if setting in {"xp_enabled", "ranking_enabled", "panel_enabled", "always_on"}:
                if value.casefold() not in {"true", "false", "on", "off"}:
                    raise ValueError("Use true ou false para esta opção.")
                parsed: object = value.casefold() in {"true", "on"}
            elif setting == "locale":
                if value not in {"pt-BR", "en-US"}:
                    raise ValueError("O idioma precisa ser pt-BR ou en-US.")
                parsed = value
            elif setting == "admin_role_ids":
                parsed = tuple(int(item.strip()) for item in value.split(",") if item.strip())
            else:
                parsed = int(value)
            guild_id = interaction.guild_id
            if guild_id is None:
                raise ValueError("Use este comando em um servidor.")
            await music.guild_settings_store.update(guild_id, {setting: parsed})
        except (ValueError, TypeError) as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        await interaction.followup.send("Configuração atualizada.", ephemeral=True)


class PlaybackControls(discord.ui.View):
    """Botões temporários para controlar a sessão de música."""

    def __init__(self, cog: Music, player: GuildPlayer) -> None:
        super().__init__(timeout=300)
        self.message: discord.Message | None = None
        self.cog = cog
        self.player = player

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        try:
            player = await self.cog.player_for_interaction(interaction)
        except MusicError as error:
            if interaction.response.is_done():
                await interaction.followup.send(str(error), ephemeral=True)
            else:
                await interaction.response.send_message(str(error), ephemeral=True)
            return False
        if player is not self.player:
            await interaction.response.send_message(
                "Esses controles pertencem a uma sessão anterior.", ephemeral=True
            )
            return False
        return True

    async def on_timeout(self) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
        if self.player.now_playing_view is self:
            self.player.now_playing_view = None

    @discord.ui.button(label="Pausar", emoji="⏸️", style=discord.ButtonStyle.secondary)
    async def pause_resume(
        self,
        interaction: discord.Interaction[commands.Bot],
        button: discord.ui.Button[PlaybackControls],
    ) -> None:
        if self.player.is_paused():
            await self.player.resume_async()
            button.label = "Pausar"
            button.emoji = "⏸️"
        elif self.player.is_playing():
            await self.player.pause_async()
            button.label = "Retomar"
            button.emoji = "▶️"
        else:
            await interaction.response.send_message("Não há áudio ativo agora.", ephemeral=True)
            return
        await interaction.response.edit_message(
            embed=self.cog.now_playing_embed(self.player),
            view=self,
        )

    @discord.ui.button(label="Pular", emoji="⏭️", style=discord.ButtonStyle.primary)
    async def skip(
        self,
        interaction: discord.Interaction[commands.Bot],
        _button: discord.ui.Button[PlaybackControls],
    ) -> None:
        member = interaction.user
        if not isinstance(member, discord.Member):
            await interaction.response.send_message(
                "Não foi possível validar seu membro.", ephemeral=True
            )
            return
        try:
            settings = await self.cog.guild_settings_store.get(self.player.voice.channel.guild.id)
            self.cog.ensure_skip_permission(member, self.player, settings)
            await self.player.skip_async()
        except MusicError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message("Música pulada.", ephemeral=True)

    @discord.ui.button(label="Parar", emoji="⏹️", style=discord.ButtonStyle.danger)
    async def stop_playback(
        self,
        interaction: discord.Interaction[commands.Bot],
        _button: discord.ui.Button[PlaybackControls],
    ) -> None:
        member = interaction.user
        settings = await self.cog.guild_settings_store.get(self.player.voice.channel.guild.id)
        if not isinstance(member, discord.Member) or not self.cog.is_dj(member, settings):
            await interaction.response.send_message(
                "Apenas o DJ ou um moderador pode interromper a música.",
                ephemeral=True,
            )
            return
        await self.player.stop_async()
        self.clear_items()
        self.stop()
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Letras", emoji="🎶", style=discord.ButtonStyle.secondary, row=1)
    async def lyrics(
        self,
        interaction: discord.Interaction[commands.Bot],
        _button: discord.ui.Button[PlaybackControls],
    ) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            message = await self.cog.current_lyrics(self.player)
        except MusicError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        await interaction.followup.send(message, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Music(bot))
    await bot.add_cog(PlayAndSyncCommands(bot))
    await bot.add_cog(QueueCommands(bot))
    await bot.add_cog(PlaylistCommands(bot))
    await bot.add_cog(MusicAdminCommands(bot))
