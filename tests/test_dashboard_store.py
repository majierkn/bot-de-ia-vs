import asyncio
from pathlib import Path

from dashboard import DashboardSession, DashboardSessionStore


def test_dashboard_session_store_survives_store_recreation(tmp_path: Path) -> None:
    async def exercise() -> None:
        database_path = tmp_path / "sessions.sqlite3"
        first_store = DashboardSessionStore(database_path)
        session = DashboardSession(
            user_id=10,
            username="listener",
            display_name="Listener",
            avatar_url=None,
            csrf_token="csrf-token",
            guilds={20: "Music Guild"},
            expires_at=9999999999,
        )
        await first_store.save("opaque-session-id", session)

        restored = await DashboardSessionStore(database_path).load()
        assert restored["opaque-session-id"] == session

        await first_store.delete("opaque-session-id")
        assert await first_store.load() == {}

    asyncio.run(exercise())
