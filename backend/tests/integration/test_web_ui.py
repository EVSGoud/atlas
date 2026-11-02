"""The web UI is its own deployment (frontend/); the API serves it at /app/ only when ATLAS_WEB_DIR is set."""
from pathlib import Path

import httpx

from atlas.api.app import create_app
from atlas.api.deps import RateLimiter

WEB = Path(__file__).resolve().parents[3] / "frontend" / "public"


async def test_api_alone_serves_no_ui(container):
    container.settings.web_dir = None                      # as in cloud mode: the web app is its own deployment
    app = create_app(container, limiter=RateLimiter(rate_per_min=6000, burst=500), run_startup=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        assert (await client.get("/app/")).status_code == 404
        assert (await client.get("/healthz")).status_code == 200


def test_local_mode_finds_the_web_app(tmp_path):
    from atlas.core.config import Settings

    assert Settings(mode="local", data_dir=tmp_path).web_dir == WEB


async def test_ui_served_from_web_dir(container):
    container.settings.web_dir = WEB
    app = create_app(container, limiter=RateLimiter(rate_per_min=6000, burst=500), run_startup=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        home = await client.get("/", follow_redirects=False)
        assert home.status_code in (302, 307) and home.headers["location"] == "/app/"
        page = await client.get("/app/")
        assert page.status_code == 200 and '<script type="module" src="js/main.js">' in page.text   # relative paths
        assert "script-src 'self'" in page.headers["content-security-policy"]
        for path, kind in (("/app/js/main.js", "javascript"), ("/app/js/views/library.js", "javascript"),
                           ("/app/app.css", "text/css"), ("/app/config.js", "javascript"),
                           ("/app/fonts/ibm-plex-sans-400.woff2", "font/woff2")):
            r = await client.get(path)
            assert r.status_code == 200 and kind in r.headers["content-type"], path
        assert 'apiBase: ""' in (await client.get("/app/config.js")).text


async def test_email_links_point_at_the_web_app(tmp_path):
    from atlas.core.config import Settings

    assert Settings(mode="local", data_dir=tmp_path).web_url == "http://127.0.0.1:8000/app/"
    s = Settings(mode="local", data_dir=tmp_path, public_base_url="https://app.example.com",
                 web_url="https://app.example.com/")
    assert s.web_url == "https://app.example.com/"
