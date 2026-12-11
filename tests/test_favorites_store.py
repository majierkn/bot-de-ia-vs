import asyncio
from pathlib import Path

from cogs.favorites_store import MusicFavoritesStore


def test_favorites_toggle_and_list(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = MusicFavoritesStore(tmp_path / "favorites.sqlite3")
        await store.initialize()
        assert await store.toggle(1, 2, "Song", "https://example.com/song", 120)
        assert not await store.toggle(1, 2, "Song", "https://example.com/song", 120)
        assert await store.list(1, 2) == []
        assert await store.list(99, 2) == []

    asyncio.run(exercise())
