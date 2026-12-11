import asyncio
from types import SimpleNamespace

import discord
import pytest
from discord.ext import commands

from cogs.music import GuildPlayer, Music, MusicError, Track
from cogs.queue_store import MusicQueueStore


class FakeVoiceClient:
    def __init__(self) -> None:
        self.playing = True
        self.paused = False
        self.connected = True
        self.source = None
        self.channel = SimpleNamespace(name="voice")

    def is_playing(self) -> bool:
        return self.playing

    def is_paused(self) -> bool:
        return self.paused

    def is_connected(self) -> bool:
        return self.connected

    def pause(self) -> None:
        self.playing = False
        self.paused = True

    def resume(self) -> None:
        self.paused = False
        self.playing = True

    def stop(self) -> None:
        self.playing = False
        self.paused = False

    async def disconnect(self, *, force: bool = False) -> None:
        self.connected = False


def make_track(number: int) -> Track:
    return Track(str(number), f"https://youtube.com/watch?v={number}", 60, "Listener", 42)


def test_music_group_keeps_discord_command_limit_with_seek() -> None:
    names = [command.name for command in Music.__cog_app_commands__]

    assert len(names) == 25
    assert "seek" in names
    assert "sync" not in names


def test_extension_reorganizes_commands_without_removing_music_aliases() -> None:
    async def exercise() -> None:
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        await bot.load_extension("cogs.music")
        names = {command.name for command in bot.tree.get_commands()}
        assert {"music", "play", "queue", "playlist", "music-admin"} <= names
        assert len(Music.__cog_app_commands__) == 25
        music_group = bot.tree.get_command("music")
        assert music_group is not None
        assert {command.name for command in music_group.commands} >= {"play", "queue", "loadplaylist"}
        queue_group = bot.tree.get_command("queue")
        assert queue_group is not None
        assert {command.name for command in queue_group.commands} >= {"move", "jump", "remove"}
        admin_group = bot.tree.get_command("music-admin")
        assert admin_group is not None
        assert {command.name for command in admin_group.commands} >= {"settings", "set"}
        assert all(command.guild_only for command in music_group.commands)
        admin_settings = next(command for command in admin_group.commands if command.name == "settings")
        assert admin_settings.default_permissions is not None
        assert admin_settings.default_permissions.administrator
        await bot.close()

    asyncio.run(exercise())


def test_play_autocomplete_caches_short_search_results() -> None:
    async def exercise() -> None:
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        music = Music(bot)
        calls = 0

        async def fake_find_tracks(query, requester):
            nonlocal calls
            calls += 1
            assert query.casefold() == "ytsearch5:midnight city"
            return [make_track(1), make_track(2)]

        music.find_tracks = fake_find_tracks
        requester = SimpleNamespace(id=42, display_name="Listener")
        first = await music.play_suggestions(1, requester, "Midnight City")
        second = await music.play_suggestions(1, requester, "midnight city")

        assert first == ["1", "2"]
        assert second == first
        assert calls == 1
        await bot.close()

    asyncio.run(exercise())


def test_cog_unload_waits_for_all_player_tasks() -> None:
    async def exercise() -> None:
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        music = Music(bot)
        finalized = asyncio.Event()

        async def worker() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                finalized.set()

        task = asyncio.create_task(worker())
        await asyncio.sleep(0)

        class FakePlayer:
            def __init__(self) -> None:
                self.closed = False
                self.task = task

            async def disconnect(self) -> None:
                self.closed = True

        async def persist_queue(_guild_id, _player) -> None:
            return None

        music.players[1] = FakePlayer()  # type: ignore[assignment]
        music.persist_queue = persist_queue  # type: ignore[method-assign]
        await music.cog_unload()

        assert task.cancelled()
        assert finalized.is_set()
        await bot.close()

    asyncio.run(exercise())


def test_guild_removal_persists_and_closes_player_task() -> None:
    async def exercise() -> None:
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        music = Music(bot)
        finalized = asyncio.Event()
        persisted = []

        async def worker() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                finalized.set()

        task = asyncio.create_task(worker())
        await asyncio.sleep(0)

        class FakePlayer:
            def __init__(self) -> None:
                self.closed = False
                self.task = task

            async def disconnect(self) -> None:
                self.closed = True

        player = FakePlayer()
        music.players[1] = player  # type: ignore[assignment]

        async def persist_queue(_guild_id, _player, *, include_current=False) -> None:
            persisted.append(include_current)

        music.persist_queue = persist_queue  # type: ignore[method-assign]
        await music.on_guild_remove(SimpleNamespace(id=1))  # type: ignore[arg-type]

        assert 1 not in music.players
        assert player.closed
        assert task.cancelled()
        assert finalized.is_set()
        assert persisted == [True]
        await bot.close()

    asyncio.run(exercise())


def test_voice_channel_deletion_closes_only_its_player() -> None:
    async def exercise() -> None:
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        music = Music(bot)
        persisted = []

        class FakePlayer:
            closed = False
            task = None
            voice = SimpleNamespace(channel=SimpleNamespace(id=42))

            async def disconnect(self) -> None:
                self.closed = True

        player = FakePlayer()
        music.players[1] = player  # type: ignore[assignment]

        async def persist_queue(_guild_id, _player, *, include_current=False) -> None:
            persisted.append(include_current)

        music.persist_queue = persist_queue  # type: ignore[method-assign]
        channel = SimpleNamespace(id=42, guild=SimpleNamespace(id=1))
        await music.on_guild_channel_delete(channel)  # type: ignore[arg-type]

        assert 1 not in music.players
        assert player.closed
        assert persisted == [True]
        await bot.close()

    asyncio.run(exercise())


def test_player_actions_share_queue_state() -> None:
    voice = FakeVoiceClient()
    player = GuildPlayer.create(voice)  # type: ignore[arg-type]
    player.current = make_track(1)
    player.enqueue([make_track(2), make_track(3)])

    player.pause()
    assert voice.paused
    player.resume()
    assert voice.playing
    player.skip()
    assert player.skip_requested
    assert not voice.playing

    removed = player.remove_from_queue(1)
    assert removed.title == "2"
    player.set_loop_mode("queue")
    assert player.stop() == 1
    assert player.loop_mode == "off"
    assert not player.queue


def test_player_queue_limit_and_remove_validation() -> None:
    player = GuildPlayer.create(FakeVoiceClient())  # type: ignore[arg-type]
    player.enqueue([make_track(number) for number in range(100)])
    with pytest.raises(MusicError, match="100 faixas"):
        player.enqueue([make_track(101)])
    with pytest.raises(MusicError, match="posição"):
        player.remove_from_queue(101)


def test_queue_move_jump_and_multi_remove_preserve_order() -> None:
    player = GuildPlayer.create(FakeVoiceClient())  # type: ignore[arg-type]
    player.enqueue([make_track(number) for number in range(1, 6)])

    assert player.jump_to_queue_position(4).title == "4"
    assert [track.title for track in player.queue] == ["4", "1", "2", "3", "5"]
    assert [track.title for track in player.remove_many_from_queue([2, 4])] == ["1", "3"]
    assert [track.title for track in player.queue] == ["4", "2", "5"]

    with pytest.raises(MusicError, match="repetir"):
        player.remove_many_from_queue([1, 1])


def test_validate_query_matches_configured_source_hosts() -> None:
    for host in (
        "youtube.com",
        "soundcloud.com",
        "open.spotify.com",
        "music.apple.com",
        "deezer.com",
        "tidal.com",
    ):
        Music.validate_query(f"https://{host}/track/example")

    with pytest.raises(MusicError, match="links"):
        Music.validate_query("https://music.amazon.com/track/example")


def test_ensure_player_running_registers_player_and_worker() -> None:
    async def exercise() -> None:
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        music = Music(bot)
        starts: list[tuple[int, GuildPlayer]] = []
        music.start_worker = lambda guild_id, player: starts.append((guild_id, player))
        voice = FakeVoiceClient()

        player = music.ensure_player_running(7, voice, text_channel_id=88)  # type: ignore[arg-type]

        assert music.players[7] is player
        assert player.text_channel_id == 88
        assert starts == [(7, player)]
        await bot.close()

    asyncio.run(exercise())


def test_voice_state_update_disconnects_only_when_channel_empties(tmp_path) -> None:
    async def exercise() -> None:
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        bot._connection.user = SimpleNamespace(id=999)
        music = Music(bot)
        music.queue_store = MusicQueueStore(tmp_path / "voice.sqlite3")
        await music.queue_store.initialize()
        channel = SimpleNamespace(id=70, members=[])
        voice = FakeVoiceClient()
        voice.channel = channel
        disconnects: list[bool] = []

        async def disconnect(*, force: bool = False) -> None:
            disconnects.append(force)
            voice.connected = False

        voice.disconnect = disconnect
        player = GuildPlayer.create(voice)  # type: ignore[arg-type]
        player.current = make_track(1)
        player.enqueue([make_track(2)])
        music.players[7] = player
        departed = SimpleNamespace(id=11, bot=False, guild=SimpleNamespace(id=7))
        bot_member = SimpleNamespace(id=999, bot=True)
        another_listener = SimpleNamespace(id=12, bot=False)

        channel.members = [departed, another_listener, bot_member]
        await music.on_voice_state_update(
            departed,
            SimpleNamespace(channel=channel),
            SimpleNamespace(channel=None),
        )
        assert music.players[7] is player
        assert not disconnects

        channel.members = [departed, bot_member]
        await music.on_voice_state_update(
            departed,
            SimpleNamespace(channel=channel),
            SimpleNamespace(channel=None),
        )
        assert 7 not in music.players
        assert player.closed
        assert disconnects == [True]
        restored = await music.queue_store.load(7)
        assert [entry.title for entry in restored] == ["1", "2"]
        await bot.close()

    asyncio.run(exercise())


def test_skip_permission_is_limited_to_requester_or_dj() -> None:
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    music = Music(bot)
    player = GuildPlayer.create(FakeVoiceClient())  # type: ignore[arg-type]
    player.current = make_track(1)
    listener_permissions = SimpleNamespace(manage_guild=False, administrator=False)
    requester = SimpleNamespace(id=42, guild_permissions=listener_permissions)
    other_listener = SimpleNamespace(id=43, guild_permissions=listener_permissions)
    dj = SimpleNamespace(
        id=43,
        guild_permissions=SimpleNamespace(manage_guild=True, administrator=False),
    )

    music.ensure_skip_permission(requester, player)  # type: ignore[arg-type]
    music.ensure_skip_permission(dj, player)  # type: ignore[arg-type]
    with pytest.raises(MusicError, match="quem pediu"):
        music.ensure_skip_permission(other_listener, player)  # type: ignore[arg-type]


def test_lavalink_events_wake_the_matching_player() -> None:
    async def exercise() -> None:
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        music = Music(bot)
        voice = SimpleNamespace()
        player = GuildPlayer.create(voice)
        music.players[7] = player

        await music.on_wavelink_track_end(SimpleNamespace(player=voice))  # type: ignore[arg-type]
        assert player.track_event.is_set()

        player.track_event.clear()
        await music.on_wavelink_track_exception(SimpleNamespace(player=voice))  # type: ignore[arg-type]
        assert player.track_event.is_set()
        assert isinstance(player.lavalink_error, MusicError)

        player.track_event.clear()
        player.lavalink_error = None
        await music.on_wavelink_track_stuck(SimpleNamespace(player=voice))  # type: ignore[arg-type]
        assert player.track_event.is_set()
        assert isinstance(player.lavalink_error, MusicError)
        await bot.close()

    asyncio.run(exercise())


def test_cog_unload_persists_pending_queue_before_disconnect(tmp_path) -> None:
    async def exercise() -> None:
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        music = Music(bot)
        music.queue_store = MusicQueueStore(tmp_path / "shutdown.sqlite3")
        await music.queue_store.initialize()
        voice = FakeVoiceClient()
        player = GuildPlayer.create(voice)
        player.queue.append(make_track(7))
        music.players[7] = player

        await music.cog_unload()

        restored = await music.queue_store.load(7)
        assert [entry.title for entry in restored] == ["7"]
        await bot.close()

    asyncio.run(exercise())
