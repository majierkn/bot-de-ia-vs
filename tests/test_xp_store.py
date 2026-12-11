import asyncio
import sqlite3
from pathlib import Path

from cogs.xp_store import MusicXPStore, xp_level


def test_xp_level_thresholds() -> None:
    assert xp_level(0) == (0, 0, 100)
    assert xp_level(99) == (0, 99, 100)
    assert xp_level(100) == (1, 0, 300)
    assert xp_level(399) == (1, 299, 300)
    assert xp_level(400) == (2, 0, 500)


def test_store_migrates_names_and_builds_leaderboard(tmp_path: Path) -> None:
    database_path = tmp_path / "legacy.sqlite3"
    connection = sqlite3.connect(database_path)
    try:
        with connection:
            connection.execute(
                "CREATE TABLE music_xp (guild_id INTEGER, user_id INTEGER, xp INTEGER, "
                "PRIMARY KEY (guild_id, user_id))"
            )
            connection.execute("INSERT INTO music_xp VALUES (7, 20, 100)")
    finally:
        connection.close()

    async def exercise_store() -> None:
        store = MusicXPStore(database_path)
        await store.initialize()
        await store.add_xp(7, 20, 50, "Listener B")
        await store.add_xp(7, 10, 150, "Listener A")
        await store.add_xp(8, 10, 900, "Other server")

        profile = await store.get_profile(7, 20)
        assert (profile.xp, profile.display_name, profile.rank) == (150, "Listener B", 2)
        assert (await store.get_profile(8, 10)).xp == 900

        def unexpected_profile_lookup(*args: object) -> None:
            raise AssertionError("leaderboard should not query profiles row-by-row")

        store._profile_sync = unexpected_profile_lookup  # type: ignore[method-assign]
        board = await store.get_leaderboard(7, limit=10)
        assert [(entry.user_id, entry.rank, entry.display_name) for _, entry in board] == [
            (10, 1, "Listener A"),
            (20, 2, "Listener B"),
        ]

    asyncio.run(exercise_store())


def test_equal_xp_rank_matches_leaderboard_order(tmp_path: Path) -> None:
    async def exercise_store() -> None:
        store = MusicXPStore(tmp_path / "ties.sqlite3")
        await store.initialize()
        await store.add_xp(9, 22, 100, "Twenty two")
        await store.add_xp(9, 11, 100, "Eleven")
        board = await store.get_leaderboard(9)
        assert [(user_id, entry.rank) for user_id, entry in board] == [(11, 1), (22, 2)]

    asyncio.run(exercise_store())
