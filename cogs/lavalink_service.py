"""Conexão opcional com um nó Lavalink v4 através do Wavelink."""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass

import discord
import httpx
import wavelink

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LavalinkSettings:
    uri: str
    password: str
    identifier: str

    @classmethod
    def from_env(cls) -> LavalinkSettings:
        uri = os.getenv("LAVALINK_URI", "http://127.0.0.1:2333").strip().rstrip("/")
        password = os.getenv("LAVALINK_PASSWORD", "").strip()
        identifier = os.getenv("LAVALINK_IDENTIFIER", "primary").strip() or "primary"
        if not password:
            raise RuntimeError("LAVALINK_PASSWORD precisa ser configurado para ativar o Lavalink.")
        if not uri.startswith(("http://", "https://")):
            raise RuntimeError("LAVALINK_URI precisa começar com http:// ou https://.")
        return cls(uri=uri, password=password, identifier=identifier)


class LavalinkService:
    def __init__(self, client: discord.Client, settings: LavalinkSettings) -> None:
        self.client = client
        self.settings = settings
        self.connected = False
        self.last_session_resumed: bool | None = None
        self.retry_task: asyncio.Task[None] | None = None
        self.connection_attempts = 0
        self.reconnections = 0

    async def connect(self) -> None:
        self.connection_attempts += 1
        node = wavelink.Node(
            identifier=self.settings.identifier,
            uri=self.settings.uri,
            password=self.settings.password,
            retries=None,
            resume_timeout=60,
        )
        await wavelink.Pool.connect(nodes=[node], client=self.client)
        self.connected = True
        logger.info("Conexão com Lavalink iniciada em %s.", self.settings.uri)

    async def start(self) -> None:
        """Inicia a conexão sem impedir o bot de subir quando o nó está indisponível."""
        if self.retry_task is None or self.retry_task.done():
            self.retry_task = asyncio.create_task(
                self._connect_until_ready(),
                name="lavalink-connect-retry",
            )

    async def _connect_until_ready(self) -> None:
        while not self.connected:
            try:
                await self.connect()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Não foi possível conectar ao Lavalink em %s; nova tentativa em 10s.",
                    self.settings.uri,
                )
                await asyncio.sleep(10)

    async def close(self) -> None:
        if self.retry_task is not None and self.retry_task is not asyncio.current_task():
            self.retry_task.cancel()
            try:
                await self.retry_task
            except asyncio.CancelledError:
                pass
            self.retry_task = None
        if self.connected:
            await wavelink.Pool.close()
            self.connected = False

    async def fetch_lyrics(self, encoded_track: str) -> dict[str, object] | None:
        """Busca letras pelo LavaLyrics sem expor a senha fora do serviço."""
        if not self.connected:
            raise RuntimeError("Lavalink não está conectado.")
        async with httpx.AsyncClient(
            base_url=self.settings.uri,
            headers={"Authorization": self.settings.password},
            timeout=15,
        ) as client:
            response = await client.get(
                "/v4/lyrics",
                params={"track": encoded_track, "skipTrackSource": "false"},
            )
            if response.status_code in {204, 404}:
                return None
            response.raise_for_status()
            payload = response.json()
            return payload if isinstance(payload, dict) else None

    async def node_ready(self, payload: wavelink.NodeReadyEventPayload) -> None:
        self.connected = True
        self.last_session_resumed = bool(getattr(payload, "resumed", False))
        if self.connection_attempts > 1 or self.last_session_resumed:
            self.reconnections += 1
        logger.info(
            "Nó Lavalink pronto: %s (sessão %s, retomada=%s).",
            payload.node.identifier,
            payload.node.session_id,
            self.last_session_resumed,
        )

    async def node_disconnected(self, node: wavelink.Node) -> None:
        self.connected = False
        self.last_session_resumed = False
        logger.warning(
            "Nó Lavalink perdeu a conexão: %s. O Wavelink tentará reconectar.", node.identifier
        )

    async def node_closed(self, node: wavelink.Node, _disconnected: list[wavelink.Player]) -> None:
        self.connected = False
        self.last_session_resumed = False
        logger.warning("Nó Lavalink fechado: %s.", node.identifier)
