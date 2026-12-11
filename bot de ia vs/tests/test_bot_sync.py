import asyncio
from pathlib import Path

import main
from main import MusicBot


def test_command_sync_is_skipped_until_forced_or_changed(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(main, "COMMAND_SYNC_STATE", tmp_path / "command-sync.json")
    monkeypatch.delenv("DEV_GUILD_ID", raising=False)

    async def exercise() -> None:
        bot = MusicBot()
        await bot.load_extension("cogs.music")
        calls = []

        async def fake_sync(*, guild=None):
            calls.append(guild)
            return bot.tree.get_commands(guild=guild)

        bot.tree.sync = fake_sync
        first = await bot.sync_application_commands()
        unchanged = await bot.sync_application_commands()
        forced = await bot.sync_application_commands(force=True)

        count = len(bot.tree.get_commands())
        assert first == (count, True)
        assert unchanged == (0, False)
        assert forced == (count, True)
        assert calls == [None, None]
        await bot.close()

    asyncio.run(exercise())
