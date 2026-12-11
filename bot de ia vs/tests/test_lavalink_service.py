import asyncio
from types import SimpleNamespace

import httpx

from cogs.lavalink_service import LavalinkService, LavalinkSettings
from cogs.music import GuildPlayer, Music, Track


def test_lavalink_retry_task_keeps_startup_non_blocking() -> None:
    async def exercise() -> None:
        service = LavalinkService(
            object(),  # type: ignore[arg-type]
            LavalinkSettings("http://127.0.0.1:2333", "secret", "test"),
        )
        attempts = 0

        async def fake_connect() -> None:
            nonlocal attempts
            attempts += 1
            service.connected = True

        service.connect = fake_connect  # type: ignore[method-assign]
        await service.start()
        assert service.retry_task is not None
        await asyncio.wait_for(service.retry_task, timeout=1)
        assert attempts == 1
        await service.close()

    asyncio.run(exercise())


def test_fetch_lyrics_uses_lavalink_endpoint_and_returns_payload(monkeypatch) -> None:
    class FakeResponse:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {"sourceName": "youtube", "text": "First line\nSecond line"}

    class FakeClient:
        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs
            self.request = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def get(self, path: str, **kwargs):
            self.request = (path, kwargs)
            return FakeResponse()

    clients: list[FakeClient] = []

    def make_client(**kwargs):
        client = FakeClient(**kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(httpx, "AsyncClient", make_client)

    async def exercise() -> None:
        service = LavalinkService(
            object(), LavalinkSettings("http://lavalink:2333", "secret", "primary")
        )
        service.connected = True
        payload = await service.fetch_lyrics("encoded-track")

        assert payload == {"sourceName": "youtube", "text": "First line\nSecond line"}
        assert clients[0].kwargs == {
            "base_url": "http://lavalink:2333",
            "headers": {"Authorization": "secret"},
            "timeout": 15,
        }
        assert clients[0].request == (
            "/v4/lyrics",
            {"params": {"track": "encoded-track", "skipTrackSource": "false"}},
        )

    asyncio.run(exercise())


def test_current_lyrics_falls_back_to_line_payload(monkeypatch) -> None:
    async def exercise() -> None:
        bot = SimpleNamespace(
            lavalink_service=SimpleNamespace(
                fetch_lyrics=lambda _encoded: _lyrics_payload(),
            )
        )
        music = Music(bot)  # type: ignore[arg-type]
        player = GuildPlayer.create(SimpleNamespace())
        player.current = Track(
            "Song",
            "https://youtube.com/watch?v=song",
            180,
            "Listener",
            42,
            lavalink_track=SimpleNamespace(encoded="encoded-track"),
        )
        monkeypatch.setattr(GuildPlayer, "uses_lavalink", property(lambda _self: True))

        result = await music.current_lyrics(player)

        assert "Letras" in result
        assert "Linha um\nLinha dois" in result

    async def _payload() -> dict[str, object]:
        return {
            "sourceName": "lrcLib",
            "text": None,
            "lines": [{"line": "Linha um"}, {"line": "Linha dois"}],
        }

    _lyrics_payload = _payload
    asyncio.run(exercise())
