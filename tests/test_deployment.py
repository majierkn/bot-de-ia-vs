from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_compose_defines_healthy_lavalink_dependency_for_bot() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))

    assert compose["services"]["lavalink"]["healthcheck"]["test"]
    bot = compose["services"]["bot"]
    assert bot["depends_on"]["lavalink"]["condition"] == "service_healthy"
    assert bot["environment"]["LAVALINK_URI"] == "http://lavalink:2333"
    assert bot["healthcheck"]["test"]


def test_container_build_keeps_ffmpeg_fallback_available() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "apt-get install -y --no-install-recommends ffmpeg" in dockerfile
    assert 'CMD ["python", "main.py"]' in dockerfile


def test_professional_dashboard_routes_and_public_pages_exist() -> None:
    from dashboard import DashboardSettings, create_dashboard_app

    class FakeBot:
        guilds = []
        latency = 0.0
        started_at = 0.0
        lavalink_service = None

        def is_ready(self) -> bool:
            return False

        def get_cog(self, _name: str):
            return None

        def get_guild(self, _guild_id: int):
            return None

    settings = DashboardSettings(
        "123", "secret", "x" * 32, "http://127.0.0.1:8080", "127.0.0.1", 8080
    )
    app = create_dashboard_app(FakeBot(), settings)
    routes = {route.path for route in app.routes}

    assert {
        "/api/guilds/{guild_id}/settings",
        "/api/guilds/{guild_id}/audit",
        "/api/guilds/{guild_id}/settings/reset",
        "/features",
        "/commands",
        "/player",
        "/privacy",
        "/terms",
    } <= routes
    for filename in ("features.html", "commands.html", "privacy.html", "terms.html"):
        assert (ROOT / "web" / filename).exists()


def test_public_site_exposes_live_product_story() -> None:
    homepage = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    stylesheet = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
    script = (ROOT / "web" / "app.js").read_text(encoding="utf-8")

    for marker in ("live-board", "steps", "public-status-guilds", "/status", "/features"):
        assert marker in homepage
    assert ".live-board" in stylesheet
    assert "renderPublicStatus" in script
