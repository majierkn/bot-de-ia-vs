import asyncio
from pathlib import Path

from cogs.queue_store import MusicQueueStore, QueueEntry


def test_queue_store_replaces_and_restores_pending_tracks(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = MusicQueueStore(tmp_path / "queue.sqlite3")
        await store.initialize()
        entries = [
            QueueEntry("Primeira", "https://example.com/1", 120, "Ana", 10, None),
            QueueEntry("Segunda", "https://example.com/2", None, "Bia", 11, "https://img/2"),
        ]

        await store.replace(123, entries)

        assert await store.load(123) == entries
        await store.replace(123, [])
        assert await store.load(123) == []

    asyncio.run(exercise())
