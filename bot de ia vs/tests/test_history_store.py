import asyncio
from pathlib import Path

from cogs.history_store import MusicHistoryStore


def test_history_store_initializes_records_and_limits_results(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = MusicHistoryStore(tmp_path / "history.sqlite3")
        await store.initialize()
        await store.record(7, "Primeira", "https://example.com/1", 60, "Ana", None)
        await store.record(7, "Segunda", "https://example.com/2", None, "Bia", "https://img")

        entries = await store.recent(7, limit=1)
        assert len(entries) == 1
        assert entries[0].title == "Segunda"
        assert entries[0].duration is None
        assert entries[0].to_dict()["playedAt"] > 0

        await store.record(7, "Primeira", "https://example.com/1", 60, "Ana", None)
        stats = await store.stats(7)
        assert stats.total_plays == 3
        assert stats.unique_tracks == 2
        assert stats.popular[0]["title"] == "Primeira"

    asyncio.run(exercise())
