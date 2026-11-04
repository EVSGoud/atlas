"""The desktop app in a real browser: a fresh `atlas serve`, opened with its launch link, then setup, every
screen, the library screen, app lock and unlock. Needs `pip install -e ".[e2e]"` and an installed Chrome or
Edge (no browser download). Run with: pytest -m e2e
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.e2e

VIEWS = ["chat", "runs", "tools", "library", "vault", "models", "account", "setup"]
PASSPHRASE = "correct horse battery"


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    data = tmp_path_factory.mktemp("atlas-e2e")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if k != "ATLAS_PLUGINS"} | {"ATLAS_DATA_DIR": str(data)}   # the app's defaults
    proc = subprocess.Popen([sys.executable, "-m", "atlas.cli", "serve", "--port", str(port)], env=env,
                            cwd=Path(__file__).resolve().parents[2], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(240):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1)
                break
            except OSError:
                time.sleep(0.25)
        else:
            pytest.fail("atlas serve didn't start")
        yield port, data
    finally:
        proc.terminate()
        proc.wait(timeout=20)


@pytest.fixture(scope="module")
def page():
    with sync_api.sync_playwright() as pw:
        browser = None
        for channel in ("chrome", "msedge"):
            try:
                browser = pw.chromium.launch(channel=channel, headless=True)
                break
            except Exception:  # that browser isn't installed
                continue
        if browser is None:
            pytest.skip("needs Chrome or Edge installed")
        pg = browser.new_page(viewport={"width": 1280, "height": 900})
        pg.errors = []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        yield pg
        browser.close()


def only(page, view):
    """Exactly one screen shows (each view, panel and label sets display, so [hidden] must win)."""
    assert [v for v in VIEWS if page.is_visible(f"#view-{v}")] == [view]
    assert not page.is_visible("#auth")


def test_desktop_app_end_to_end(server, page):
    port, data = server
    page.goto(f"http://127.0.0.1:{port}/app/")
    page.wait_for_selector("#auth:not([hidden])")
    assert "Open Atlas from the app" in page.inner_text("#auth-title")
    assert not page.is_visible("#shell") and not page.is_visible("#auth-email")

    launch = json.loads((data / "launch.json").read_text())
    page.goto(f"{launch['url']}#launch={launch['token']}")          # same document: handled on hashchange
    page.wait_for_selector("#view-setup:not([hidden])")
    assert "#launch" not in page.url
    only(page, "setup")
    assert page.is_visible("#wiz-1") and not page.is_visible("#wiz-2")
    page.click("#wiz-next-1")
    page.wait_for_selector("#wiz-2:not([hidden])")
    page.click("#wiz-skip-2")
    page.click("#wiz-finish")
    page.wait_for_selector("#view-chat:not([hidden])")

    for v in ("runs", "tools", "vault", "models", "account", "chat"):
        page.click(f"a[data-view={v}]")
        page.wait_for_selector(f"#view-{v}:not([hidden])")
        only(page, v)
    assert page.locator("#chat-suggestions .chip").count() >= 3 and page.is_visible("#chat-empty")
    page.click("a[data-view=runs]")
    assert "becomes a run" in page.inner_text("#view-runs .lede")
    page.click("a[data-view=tools]")
    page.wait_for_selector("#tools-count:has-text('tools')")
    page.wait_for_selector(".app-card[data-app=laptop]")              # built-in apps, with their icons
    page.click(".app-card[data-app=laptop]")
    page.wait_for_selector("#tools-app:not([hidden]) .tool-row")
    assert "This computer" in page.inner_text("#tools-app h3")
    logos = page.eval_on_selector_all("img.tile", "imgs => imgs.map(i => i.complete && i.naturalWidth > 0)")
    assert all(logos)                                                # any brand logos served (type, CSP) and drawn

    page.click("[data-tab=add]")                                     # a tool, from the form to the registry
    page.fill("#add-app", "crm")
    page.fill("#add-name", "add_note")
    page.fill("#add-description", "Add a note to a customer record.")
    page.fill("#add-endpoint", "https://crm.example.com/customers/{customer_id}/notes")
    page.wait_for_selector("#add-preview .preview-tool")
    assert "customer_id in the URL" in page.inner_text("#add-preview")
    page.fill("#add-endpoint", "ftp://crm.example.com/notes")        # a refusal blocks saving
    page.wait_for_selector("#add-preview .bad")
    assert page.is_disabled("#add-save")
    page.fill("#add-endpoint", "https://crm.example.com/customers/{customer_id}/notes")
    page.wait_for_selector("#add-save:not([disabled])")
    page.click("#add-save")
    page.wait_for_selector("#reg-detail:not([hidden])")
    assert "crm__add_note" in page.inner_text("#reg-detail") and "crm__add_note" in page.inner_text("#reg-rows tr.active")
    page.fill("#reg-q", "add_note")
    page.wait_for_selector("#reg-shown:has-text('of 1')")
    page.click("#reg-detail button:has-text('Edit')")                # opens as its contract, and says it replaces itself
    page.wait_for_selector("#add-preview:has-text('replaces a tool')")
    page.click("[data-tab=registry]")
    page.once("dialog", lambda d: d.accept())
    page.click("#reg-detail button:has-text('Remove')")
    page.wait_for_selector("#reg-rows:has-text('Nothing matches')")
    page.click("[data-tab=apps]")

    page.click("a[data-view=library]")                              # without the library extra it explains why
    page.wait_for_selector("#lib-job .pill")
    only(page, "library")
    page.click("#lib-browse")
    page.wait_for_selector("#lib-picker:not([hidden]) .picker-list")

    page.click("a[data-view=account]")
    page.wait_for_selector("#acct-lock:not([hidden])")
    assert page.is_hidden("#acct-password-form") and page.is_hidden("#signout")
    page.fill("#acct-lock-new", PASSPHRASE)
    page.click("#acct-lock-submit")
    page.wait_for_selector("#signout:not([hidden])")
    page.click("#signout")
    page.wait_for_selector("#auth:not([hidden])")
    assert "locked" in page.inner_text("#auth-title").lower()
    page.fill("#auth-password", "wrong passphrase")
    page.click("#auth-login")
    page.wait_for_selector("#auth-error:not([hidden])")
    page.fill("#auth-password", PASSPHRASE)
    page.click("#auth-login")
    page.wait_for_selector("#shell:not([hidden])")

    page.reload()                                                    # the cookie keeps the session
    page.wait_for_selector("#shell:not([hidden])")
    assert page.errors == []
