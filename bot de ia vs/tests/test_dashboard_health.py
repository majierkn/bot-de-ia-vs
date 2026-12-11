import asyncio
from types import SimpleNamespace

import httpx

from dashboard import DashboardSettings, create_dashboard_app


class FakeBot:
    def __init__(self, ready: bool) -> None:
        self.ready = ready
        self.guilds: list[object] = [SimpleNamespace(id=1)]
        self.latency = 0.025
        self.started_at = 100.0
        self.lavalink_service = None

    def is_ready(self) -> bool:
        return self.ready

    def get_cog(self, _name: str) -> None:
        return None


def test_health_endpoints_report_ready_and_unready_states() -> None:
    async def exercise() -> None:
        settings = DashboardSettings(
            "123",
            "secret",
            "x" * 32,
            "http://127.0.0.1:8080",
            "127.0.0.1",
            8080,
        )
        transport = httpx.ASGITransport(app=create_dashboard_app(FakeBot(True), settings))
        async with httpx.AsyncClient(transport=transport, base_url=settings.base_url) as client:
            status = await client.get("/api/status")
            health = await client.get("/healthz")
            metrics = await client.get("/metrics")
            assert status.status_code == 200
            assert status.json()["audioBackend"] == "ffmpeg"
            assert health.status_code == 200
            assert health.json()["status"] == "ok"
            assert metrics.status_code == 200
            assert "ritmo_ready 1" in metrics.text
            assert "ritmo_active_players 0" in metrics.text

        unready_transport = httpx.ASGITransport(app=create_dashboard_app(FakeBot(False), settings))
        async with httpx.AsyncClient(
            transport=unready_transport,
            base_url=settings.base_url,
        ) as client:
            health = await client.get("/healthz")
            assert health.status_code == 503

        lavalink_offline_bot = FakeBot(True)
        lavalink_offline_bot.lavalink_service = SimpleNamespace(
            connected=False,
            last_session_resumed=None,
        )
        offline_transport = httpx.ASGITransport(
            app=create_dashboard_app(lavalink_offline_bot, settings)
        )
        async with httpx.AsyncClient(
            transport=offline_transport,
            base_url=settings.base_url,
        ) as client:
            health = await client.get("/healthz")
            assert health.status_code == 503

    asyncio.run(exercise())
