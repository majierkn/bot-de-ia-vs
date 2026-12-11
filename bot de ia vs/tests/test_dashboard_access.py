from __future__ import annotations

import asyncio
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.testclient import TestClient

import dashboard
from cogs.guild_settings_store import GuildSettings
from dashboard import ControlRequest, DashboardSettings, create_dashboard_app


class StubResponse:
    def __init__(self, value: object) -> None:
        self.value = value

    def raise_for_status(self) -> None:
        return None

    def json(self) -> object:
        return self.value


def test_dashboard_queue_control_requests_validate_positions() -> None:
    assert ControlRequest(action="move", position=2, destination=1).destination == 1
    assert ControlRequest(action="remove_many", positions=[1, 3]).positions == [1, 3]
    assert ControlRequest(action="jump", position=4).position == 4


class StubDiscordClient:
    def __init__(self, **_kwargs: object) -> None:
        return None

    async def __aenter__(self) -> StubDiscordClient:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def post(self, _url: str, **_kwargs: object) -> StubResponse:
        return StubResponse({"access_token": "test-token"})

    async def get(self, url: str, **_kwargs: object) -> StubResponse:
        if url.endswith("/users/@me"):
            return StubResponse({"id": "10", "username": "listener"})
        return StubResponse([{"id": "1", "name": "Test Guild", "permissions": "32"}])


class FakeGuildSettingsStore:
    def __init__(self) -> None:
        self.value = GuildSettings(guild_id=1, admin_role_ids=(90,))

    async def get(self, _guild_id: int) -> GuildSettings:
        return self.value


class FakeAuditLogStore:
    async def initialize(self) -> None:
        return None

    async def list(self, _guild_id: int) -> list[object]:
        return []


class FakeMusic:
    def __init__(self) -> None:
        self.guild_settings_store = FakeGuildSettingsStore()
        self.players: dict[int, object] = {}


class FakeMember:
    def __init__(self) -> None:
        self.id = 10
        self.roles: list[object] = []
        self.guild_permissions = SimpleNamespace(administrator=False, manage_guild=False)


class FakeGuild:
    id = 1
    owner_id = 99
    icon = None

    def __init__(self, member: FakeMember) -> None:
        self.member = member
        self.active = True

    def get_member(self, user_id: int) -> FakeMember | None:
        return self.member if self.active and user_id == self.member.id else None

    async def fetch_member(self, user_id: int) -> FakeMember:
        if self.active and user_id == self.member.id:
            return self.member
        return None  # type: ignore[return-value]

    def get_channel(self, _channel_id: int) -> None:
        return None


class FakeBot:
    def __init__(self, guild: FakeGuild, music: FakeMusic) -> None:
        self.guilds = [guild]
        self.guild = guild
        self.music = music

    def get_guild(self, guild_id: int) -> FakeGuild | None:
        return self.guild if guild_id == self.guild.id else None

    def get_cog(self, name: str) -> FakeMusic | None:
        return self.music if name == "Music" else None


async def authenticated_client(monkeypatch, tmp_path, member: FakeMember, music: FakeMusic):
    store = dashboard.DashboardSessionStore
    monkeypatch.setattr(
        dashboard,
        "DashboardSessionStore",
        lambda *_args, **_kwargs: store(tmp_path / "sessions.sqlite3"),
    )
    await dashboard.DashboardSessionStore().load()
    monkeypatch.setattr(dashboard, "AuditLogStore", FakeAuditLogStore)
    guild = FakeGuild(member)
    app = create_dashboard_app(FakeBot(guild, music), DashboardSettings(
        "123", "secret", "x" * 32, "http://testserver", "127.0.0.1", 8080
    ))
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    )
    login = await client.get("/auth/discord")
    state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(dashboard.httpx, "AsyncClient", StubDiscordClient)
    await client.get("/auth/discord/callback", params={"code": "code", "state": state})
    monkeypatch.setattr(dashboard.httpx, "AsyncClient", real_async_client)
    return client, guild


def test_settings_and_audit_require_current_admin_role(monkeypatch, tmp_path) -> None:
    async def exercise() -> None:
        member = FakeMember()
        music = FakeMusic()
        client, _guild = await authenticated_client(monkeypatch, tmp_path, member, music)
        try:
            settings = await client.get("/api/guilds/1/settings")
            assert settings.status_code == 403
            assert (await client.get("/api/guilds/1/audit")).status_code == 403

            member.roles = [SimpleNamespace(id=90)]
            monkeypatch.setattr(dashboard, "GUILD_ACCESS_CACHE_SECONDS", 0)
            settings = await client.get("/api/guilds/1/settings")
            assert settings.status_code == 200
            assert (await client.get("/api/guilds/1/audit")).status_code == 200
            guilds = await client.get("/api/guilds")
            assert guilds.json()[0]["accessLevel"] == "admin"
        finally:
            await client.aclose()

    asyncio.run(exercise())


def test_revoked_admin_role_is_rechecked_for_settings(monkeypatch, tmp_path) -> None:
    async def exercise() -> None:
        member = FakeMember()
        member.roles = [SimpleNamespace(id=90)]
        client, _guild = await authenticated_client(monkeypatch, tmp_path, member, FakeMusic())
        monkeypatch.setattr(dashboard, "GUILD_ACCESS_CACHE_SECONDS", 0)
        try:
            assert (await client.get("/api/guilds/1/settings")).status_code == 200
            member.roles = []
            assert (await client.get("/api/guilds/1/settings")).status_code == 403
        finally:
            await client.aclose()

    asyncio.run(exercise())


def test_settings_require_session_and_reject_invalid_csrf_or_origin(monkeypatch, tmp_path) -> None:
    async def exercise() -> None:
        settings = DashboardSettings(
            "123", "secret", "x" * 32, "http://testserver", "127.0.0.1", 8080
        )
        app = create_dashboard_app(FakeBot(FakeGuild(FakeMember()), FakeMusic()), settings)
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        )
        try:
            assert (await client.get("/api/guilds/1/settings")).status_code == 401
        finally:
            await client.aclose()

        member = FakeMember()
        member.roles = [SimpleNamespace(id=90)]
        client, _guild = await authenticated_client(monkeypatch, tmp_path, member, FakeMusic())
        monkeypatch.setattr(dashboard, "GUILD_ACCESS_CACHE_SECONDS", 0)
        try:
            user = (await client.get("/api/session")).json()
            body = {"queue_limit": 50}
            wrong_origin = await client.patch(
                "/api/guilds/1/settings",
                json=body,
                headers={"Origin": "https://attacker.invalid", "X-CSRF-Token": user["csrfToken"]},
            )
            wrong_token = await client.patch(
                "/api/guilds/1/settings",
                json=body,
                headers={"Origin": "http://testserver", "X-CSRF-Token": "invalid"},
            )
            assert wrong_origin.status_code == 403
            assert wrong_token.status_code == 403
        finally:
            await client.aclose()

    asyncio.run(exercise())


def test_player_websocket_closes_when_membership_is_revoked(monkeypatch, tmp_path) -> None:
    member = FakeMember()
    client, guild = asyncio.run(authenticated_client(monkeypatch, tmp_path, member, FakeMusic()))
    cookies = dict(client.cookies)
    asyncio.run(client.aclose())
    monkeypatch.setattr(dashboard, "WEBSOCKET_ACCESS_RECHECK_SECONDS", 0)
    settings = DashboardSettings(
        "123", "secret", "x" * 32, "http://testserver", "127.0.0.1", 8080
    )
    app = create_dashboard_app(FakeBot(guild, FakeMusic()), settings)
    # Use the original session store rows for this app instance through its normal startup.
    with TestClient(app) as ws_client:
        with ws_client.websocket_connect(
            "/ws/guilds/1/player", headers={"Origin": "http://testserver"}, cookies=cookies
        ) as websocket:
            assert websocket.receive_json()["type"] == "player"
            guild.active = False
            try:
                websocket.receive_json()
            except Exception as error:
                assert getattr(error, "code", None) == 4403
            else:
                raise AssertionError("the player stream stayed open after access was revoked")


def test_dashboard_session_database_is_authoritative(monkeypatch, tmp_path) -> None:
    async def exercise() -> None:
        member = FakeMember()
        client, _guild = await authenticated_client(monkeypatch, tmp_path, member, FakeMusic())
        try:
            store = dashboard.DashboardSessionStore(tmp_path / "sessions.sqlite3")
            sessions = await store.load()
            session_id = next(iter(sessions))
            await store.delete(session_id)
            assert (await client.get("/api/session")).status_code == 401
        finally:
            await client.aclose()

    asyncio.run(exercise())
