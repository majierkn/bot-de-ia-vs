"""Tipos de faixa e estado de reprodução isolados dos comandos."""

from __future__ import annotations

import asyncio
import random
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, cast

import discord
import wavelink

MAX_QUEUE_SIZE = 100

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
    now_playing_view: discord.ui.View | None = None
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

    def jump_to_queue_position(self, position: int) -> Track:
        """Move uma faixa para o início da fila sem descartar as demais."""
        if position < 1 or position > len(self.queue):
            raise MusicError("Não existe uma música nessa posição da fila.")
        tracks = list(self.queue)
        selected = tracks.pop(position - 1)
        self.queue = deque([selected, *tracks])
        return selected

    def remove_many_from_queue(self, positions: list[int]) -> list[Track]:
        """Remove posições únicas em uma única alteração, preservando a ordem do retorno."""
        if not positions:
            raise MusicError("Informe pelo menos uma posição para remover.")
        if len(set(positions)) != len(positions):
            raise MusicError("As posições para remover não podem se repetir.")
        if any(position < 1 or position > len(self.queue) for position in positions):
            raise MusicError("Uma ou mais posições não existem na fila.")
        tracks = list(self.queue)
        removed = [tracks[position - 1] for position in sorted(positions)]
        for position in sorted(positions, reverse=True):
            tracks.pop(position - 1)
        self.queue = deque(tracks)
        return removed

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
