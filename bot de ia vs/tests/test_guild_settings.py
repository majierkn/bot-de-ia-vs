import asyncio

from cogs.audit_store import AuditLogStore
from cogs.guild_settings_store import GuildSettingsStore


def test_guild_settings_have_safe_defaults_and_update_atomically(tmp_path) -> None:
    async def exercise() -> None:
        store = GuildSettingsStore(tmp_path / "settings.sqlite3")
        await store.initialize()

        defaults = await store.get(42)
        assert defaults.guild_id == 42
        assert defaults.default_volume == 50
        assert defaults.queue_limit == 100
        assert defaults.plan == "free"

        before, after = await store.update(
            42,
            {"default_volume": 70, "admin_role_ids": [11, 12], "logs_enabled": True},
        )
        assert before.default_volume == 50
        assert after.default_volume == 70
        assert after.admin_role_ids == (11, 12)
        assert after.logs_enabled
        assert (await store.get(42)) == after

    asyncio.run(exercise())


def test_guild_settings_reject_unknown_fields_and_reset(tmp_path) -> None:
    async def exercise() -> None:
        store = GuildSettingsStore(tmp_path / "settings.sqlite3")
        await store.initialize()
        await store.update(42, {"always_on": True, "queue_limit": 25})

        try:
            await store.update(42, {"not_a_setting": True})
        except ValueError as error:
            assert "not_a_setting" in str(error)
        else:
            raise AssertionError("unknown setting was accepted")

        _before, reset = await store.reset(42)
        assert reset.always_on is False
        assert reset.queue_limit == 100

    asyncio.run(exercise())


def test_concurrent_settings_updates_preserve_both_changes(tmp_path) -> None:
    async def exercise() -> None:
        store = GuildSettingsStore(tmp_path / "settings.sqlite3")
        await store.initialize()
        await store.get(42)

        await asyncio.gather(
            store.update(42, {"default_volume": 75}),
            store.update(42, {"queue_limit": 40}),
        )

        final = await store.get(42)
        assert final.default_volume == 75
        assert final.queue_limit == 40

    asyncio.run(exercise())


def test_audit_log_is_ordered_and_limited(tmp_path) -> None:
    async def exercise() -> None:
        store = AuditLogStore(tmp_path / "audit.sqlite3")
        await store.initialize()
        await store.record(
            42, 100, "settings.updated", {"default_volume": {"before": 50, "after": 70}}
        )
        await store.record(42, 101, "settings.reset", {"queue_limit": {"before": 25, "after": 100}})

        entries = await store.list(42, limit=1)
        assert len(entries) == 1
        assert entries[0].action == "settings.reset"
        assert entries[0].user_id == 101
        assert entries[0].to_dict()["guildId"] == 42

    asyncio.run(exercise())
