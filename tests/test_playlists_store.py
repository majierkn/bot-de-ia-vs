import asyncio
from pathlib import Path

import pytest

from cogs.playlists_store import MusicPlaylistsStore, PlaylistTrack


def test_playlist_store_replaces_and_reads_tracks(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = MusicPlaylistsStore(tmp_path / "playlists.sqlite3")
        await store.initialize()
        tracks = [PlaylistTrack("Song", "https://example.com/song", 90, None)]
        await store.save(1, 2, "Favorites", tracks)
        await store.save(
            1, 2, "Favorites", tracks + [PlaylistTrack("Two", "https://example.com/2", None, None)]
        )

        summaries = await store.list(1, 2)
        assert [(entry.name, entry.track_count) for entry in summaries] == [("Favorites", 2)]
        loaded = await store.get(1, 2, "Favorites")
        assert [entry.title for entry in loaded] == ["Song", "Two"]

    asyncio.run(exercise())


def test_playlist_store_rejects_blank_names(tmp_path: Path) -> None:
    async def exercise() -> None:
        store = MusicPlaylistsStore(tmp_path / "playlists.sqlite3")
        await store.initialize()
        with pytest.raises(ValueError, match="nome da playlist"):
            await store.save(
                1,
                2,
                "   ",
                [PlaylistTrack("Track", "https://example.com", 1, None)],
            )

    asyncio.run(exercise())
