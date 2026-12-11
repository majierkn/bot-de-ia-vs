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

    assert "apt-get install -y --no-install-recommends ca-certificates curl ffmpeg unzip" in dockerfile
    assert 'CMD ["python", "main.py"]' in dockerfile
    assert "AS builder" in dockerfile
    assert "USER ritmo" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "DENO_VERSION" in dockerfile


def test_lite_and_full_profiles_have_small_explicit_resource_limits() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    assert "lite" in services["bot-lite"]["profiles"]
    assert services["bot-lite"]["environment"]["LAVALINK_ENABLED"] == "false"
    assert "full" in services["bot"]["profiles"]
    assert "full" in services["lavalink"]["profiles"]
    assert services["lavalink"]["environment"]["_JAVA_OPTIONS"] == "-Xmx${LAVALINK_MAX_HEAP:-256m}"
    assert services["lavalink"]["mem_limit"] == "${LAVALINK_MEMORY_LIMIT:-384m}"
    assert services["bot-lite"]["mem_limit"] == "300m"
    assert services["bot-lite"]["cpus"] == "1.0"


def test_python_and_ytdlp_versions_are_consistent_and_build_context_is_clean() -> None:
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    pyright = (ROOT / "pyrightconfig.json").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert 'target-version = "py312"' in project
    assert 'pythonVersion = "3.12"' in project
    assert '"pythonVersion": "3.12"' in pyright
    assert "Python 3.12" in readme
    assert "yt-dlp[default]==2026.12.06" in requirements
    for entry in (".env", "data/", "__pycache__/", "*.pyc", "*.log"):
        assert entry in dockerignore
    assert "python:3.12-slim" in dockerfile


def test_panel_uses_system_theme_and_reconnects_with_bounded_backoff() -> None:
    stylesheet = (ROOT / "web" / "panel.css").read_text(encoding="utf-8")
    script = (ROOT / "web" / "panel.js").read_text(encoding="utf-8")

    assert "prefers-color-scheme: dark" in stylesheet
    assert "prefers-reduced-motion" in stylesheet
    assert "Reconectando ao player" in script
    assert "Math.min(1000 * 2 ** Math.min(playerSocketFailures, 5), 30000)" in script
    assert "innerHTML" not in script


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
