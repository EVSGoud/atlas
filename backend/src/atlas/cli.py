"""`atlas` command line.

    atlas serve [--open]   run the API (local mode applies migrations automatically; --open opens the app)
    atlas open             open the running local app in the browser
    atlas migrate          apply database migrations (cloud deployments run this once per release)
    atlas worker           run a background worker (cloud mode)
    atlas create-admin     create an account from the terminal
    atlas backup [PATH] [--with-keys]   back up the local data folder to a zip (see services/backup.py)
    atlas restore PATH     restore a backup into ATLAS_DATA_DIR (stop Atlas first)
    atlas library index    index ATLAS_LIBRARY_ROOTS (or --root) into the local library
    atlas library search   search the library;  atlas library watch: keep it current
    atlas catalog import-aci PATH   import ACI.dev integrations (REST functions) into the shared catalog
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
from typing import Any

from atlas.core.config import get_settings


def alembic_config(url: str) -> Any:
    """The Alembic configuration for the migrations, pointed at a database URL."""
    from alembic.config import Config
    cfg = Config()
    cfg.set_main_option("script_location", "atlas.infra.db:migrations")
    cfg.attributes["url"] = url
    cfg.attributes["configure_logger"] = False
    return cfg


def migrate(url: str | None = None) -> None:
    """Bring the database schema up to date (`atlas migrate`)."""
    from alembic import command
    command.upgrade(alembic_config(url or get_settings().database_url), "head")


def serve(host: str, port: int, open_browser: bool = False) -> None:
    """Run Atlas: the API and, on the desktop, the web app (`atlas serve`); optionally open the browser."""
    import uvicorn

    from atlas.api.app import LOOPBACK, create_app
    from atlas.container import Container
    from atlas.core.logging import setup_logging

    settings = get_settings()
    setup_logging(settings.log_level, settings.log_json)
    if settings.mode == "local":
        if host not in LOOPBACK:
            raise SystemExit(f"local mode only listens on this computer (not {host}); use cloud mode to serve others")
        migrate(settings.database_url)
    c = Container(settings, plugins=settings.plugins)
    if c.desktop:
        c.desktop.url = f"http://127.0.0.1:{port}/app/" if settings.web_dir else f"http://127.0.0.1:{port}/docs"
        c.desktop.new_launch_token()
        print(f"Atlas is starting. Open it with `atlas open`, or this one-time link:\n  {c.desktop.launch_url()}")
        if open_browser:
            _open_when_ready(f"http://127.0.0.1:{port}/healthz", c.desktop.launch_url)
    # behind a load balancer, trust its X-Forwarded-For / -Proto only (sign-in rate limits key on the client IP)
    uvicorn.run(create_app(c), host=host, port=port,
                proxy_headers=True, forwarded_allow_ips=settings.forwarded_allow_ips, server_header=False)


def _open_when_ready(health: str, url: Any) -> None:
    """Opens the browser once the server answers (url() is read then: the token may have rotated)."""
    import threading
    import time
    import urllib.request
    import webbrowser

    def wait() -> None:
        for _ in range(120):
            try:
                urllib.request.urlopen(health, timeout=1)  # noqa: S310  fixed http://127.0.0.1 URL
                webbrowser.open(url())
                return
            except OSError:
                time.sleep(0.25)
    threading.Thread(target=wait, daemon=True).start()


def open_app() -> None:
    """Open the running desktop app in the browser (`atlas open`)."""
    import webbrowser

    from atlas.services.desktop import read_launch_file
    try:
        launch = read_launch_file(get_settings().data_dir)
    except Exception as e:  # noqa: BLE001
        raise SystemExit(str(e)) from e
    webbrowser.open(f"{launch['url']}#launch={launch['token']}")
    print(f"opened {launch['url']}")


async def _create_admin(email: str, password: str) -> None:
    """Creates (or promotes) a verified admin. In cloud mode this is how the first admin is made."""
    from atlas.container import Container
    c = Container(get_settings())
    async with c.db.session() as s:
        print(await c.auth.create_admin(s, email, password))
    await c.db.dispose()


def library(args: Any) -> None:
    """The `atlas library` commands: index folders, search, watch, and show stats."""
    import time

    from atlas.library import Library, LibraryConfig

    settings = get_settings()
    roots = args.root or list(settings.library_roots)
    if args.action in ("index", "watch") and not roots:
        raise SystemExit("no folders to index: pass --root or set ATLAS_LIBRARY_ROOTS")
    lib = Library(LibraryConfig(db_path=settings.data_dir / "library.db", roots=roots,
                                captions=not args.no_captions), rebuild=args.rebuild)
    try:
        if args.action == "index":
            print(lib.index(progress=print).summary())
        elif args.action == "search":
            out = lib.search(" ".join(args.query), k=args.limit)
            print(f"{out['ms']} ms")
            for r in out["results"]:
                page = f" p.{r['best']['page']}" if r["best"].get("page") else ""
                print(f"  {r['score']:.3f}  {r['path']}{page}  via {', '.join(r['via'])}")
        elif args.action == "watch":
            lib.watch(on_change=lambda r: print(r.summary()))
            print(f"watching {', '.join(map(str, lib.cfg.roots))} (Ctrl+C to stop)")
            while True:
                time.sleep(1)
        elif args.action == "stats":
            for k, v in lib.stats().items():
                print(f"{k:14} {v}")
    except KeyboardInterrupt:
        pass
    finally:
        lib.close()


def backup_or_restore(args: Any) -> None:
    """`atlas backup` and `atlas restore`: save the data folder to a zip, or bring one back."""
    import os
    import time
    import zipfile
    from pathlib import Path

    from atlas.services import backup
    settings = get_settings()
    if settings.mode != "local":
        raise SystemExit("backup and restore are for local mode; back up the cloud database with its own tools")
    phrase = os.environ.pop("ATLAS_BACKUP_PASSPHRASE", "")             # env for scripted use
    try:
        if args.cmd == "backup":
            dest = Path(args.path or Path.home() / f"atlas-backup-{time.strftime('%Y%m%d-%H%M')}.zip").expanduser()
            keys = None
            if args.with_keys:
                if not phrase:
                    phrase = getpass.getpass("backup passphrase: ")
                    if phrase != getpass.getpass("again: "):
                        raise SystemExit("the passphrases don't match")
                keys = {"jwt.key": settings.secret_key, "fernet.key": settings.encryption_key}
            out = backup.backup(settings.data_dir, dest, keys=keys, passphrase=phrase)
            print(f"backed up {', '.join(out['files'])} to {out['path']} ({out['bytes'] / 1e6:.1f} MB)")
            if not keys:
                print("the keys aren't in it: it restores for you on this computer. Use --with-keys for another one.")
        else:
            archive = Path(args.path).expanduser()
            with zipfile.ZipFile(archive) as z:
                if "keys.enc" in z.namelist() and not phrase:
                    phrase = getpass.getpass("backup passphrase: ")
            out = backup.restore(archive, settings.data_dir, passphrase=phrase, force=args.force)
            print(f"restored {', '.join(out['restored'])} into {settings.data_dir}")
            for note in out["notes"]:
                print(note)
    except (ValueError, OSError) as e:
        raise SystemExit(str(e)) from e


async def _import_aci(apps_dir: str, only: list[str] | None) -> None:
    from pathlib import Path

    from atlas.container import Container
    from atlas.infra.embeddings.providers import HashingEmbedder
    from atlas.integrations import aci

    settings = get_settings()
    if settings.mode == "local":
        migrate(settings.database_url)
    report = aci.load(Path(apps_dir), {a.lower() for a in only} if only else None)
    c = Container(settings)
    from atlas.infra.db.repositories import OAuthProviderRepo
    async with c.db.session() as s:
        changed = await c.catalog.sync_shared(s, report.cards, HashingEmbedder())
        for p in report.providers:                  # endpoints only; an admin adds each OAuth client later
            await OAuthProviderRepo(s).upsert(p.pop("auth_ref"), **p)
        await s.commit()
    await c.db.dispose()
    by_risk: dict[str, int] = {}
    for card in report.cards:
        by_risk[card.risk.value] = by_risk.get(card.risk.value, 0) + 1
    print(f"{len(report.apps)} apps, {len(report.cards)} tools imported ({changed} new or changed), "
          f"{len(report.skipped)} skipped; by risk: {by_risk}; {len(report.providers)} apps with OAuth sign-in")
    for name, why in report.skipped[:20]:
        print(f"  skipped {name}: {why}")


async def _benchmark(cases: str | None, embedder: str, model: str) -> None:
    from pathlib import Path

    from atlas.container import Container
    from atlas.infra.embeddings.providers import HashingEmbedder, LocalEmbedder
    from atlas.integrations import benchmark

    c = Container(get_settings())
    emb = LocalEmbedder(model) if embedder == "local" else HashingEmbedder()
    async with c.db.session() as s:
        res = await benchmark.run(s, c.catalog, c.index, emb, benchmark.load_cases(Path(cases) if cases else None))
    await c.db.dispose()
    print(res.summary())
    for m in res.misses:
        print(f"  rank {m['rank'] or '>30'}: {m['request']!r} wanted {m['expect'][0]}, got {m['got']}")


async def _enrich(only: list[str] | None, limit: int) -> None:
    """LLM-written descriptions, example requests and when-not-to-use for imported catalog tools."""
    from atlas.container import Container
    from atlas.infra.embeddings.providers import HashingEmbedder
    from atlas.services.onboarding import enrich

    settings = get_settings()
    c = Container(settings)
    chat = c.models._default_chat(small=True)
    if chat is None:
        raise SystemExit("set ATLAS_DEFAULT_LLM_PROVIDER / _MODEL (and _API_KEY or _BASE_URL) to enrich the catalog")
    from atlas.infra.llm.providers import RoleLLM
    llm = RoleLLM(chat)
    done = 0
    async with c.db.session() as s:
        tools = await c.catalog.toolset(s, "enrich")
        todo = [t for t in tools.all() if t.source == "catalog" and not t.enriched_description
                and (not only or t.app in only)][:limit]
        sem = asyncio.Semaphore(4)

        async def one(card):  # type: ignore[no-untyped-def]
            async with sem:
                return await enrich(llm, card)
        for card in await asyncio.gather(*(one(t) for t in todo)):
            if card.enriched_description:
                await c.catalog.upsert(s, card, owner_id=None, embedder=HashingEmbedder())
                done += 1
        if done:
            await c.catalog.bump(s)
        await s.commit()
    await c.db.dispose()
    print(f"enriched {done} of {len(todo)} tools ({llm.calls} model calls)")


def main(argv: list[str] | None = None) -> None:
    """The `atlas` command line: parses the command and runs it."""
    parser = argparse.ArgumentParser(prog="atlas")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("serve")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8000)
    sp.add_argument("--open", action="store_true", help="open the app in the browser once it's running")
    sub.add_parser("open", help="open the running local app in the browser")
    sub.add_parser("migrate")
    sub.add_parser("worker")
    ca = sub.add_parser("create-admin")
    ca.add_argument("email")
    bk = sub.add_parser("backup", help="back up the local data folder to a zip")
    bk.add_argument("path", nargs="?", help="where to write it (default: atlas-backup-<date>.zip in your home folder)")
    bk.add_argument("--with-keys", action="store_true",
                    help="include the encryption keys, protected by a passphrase (needed on another computer)")
    rs = sub.add_parser("restore", help="restore a backup into the data folder (stop Atlas first)")
    rs.add_argument("path")
    rs.add_argument("--force", action="store_true", help="overwrite a data folder that isn't empty")
    lb = sub.add_parser("library", help="local multimodal file library")
    lb.add_argument("action", choices=["index", "search", "watch", "stats"])
    lb.add_argument("query", nargs="*")
    lb.add_argument("--root", action="append", help="folder to index (repeatable)")
    lb.add_argument("--limit", type=int, default=8)
    lb.add_argument("--rebuild", action="store_true", help="delete the index and start over")
    lb.add_argument("--no-captions", action="store_true", help="skip Florence-2 captions (faster on CPU)")
    cat = sub.add_parser("catalog", help="shared tool catalog")
    cat.add_argument("action", choices=["import-aci", "benchmark", "enrich"])
    cat.add_argument("path", nargs="?", help="import-aci: ACI's backend/apps folder; benchmark: a cases file")
    cat.add_argument("--apps", help="comma-separated app names (default: all)")
    cat.add_argument("--embedder", choices=["hashing", "local"], default="hashing", help="benchmark: embedding to test")
    cat.add_argument("--model", default="BAAI/bge-small-en-v1.5", help="benchmark: local embedding model")
    cat.add_argument("--limit", type=int, default=2000, help="enrich: at most this many tools")
    args = parser.parse_args(argv)
    if args.cmd == "catalog":
        apps = args.apps.split(",") if args.apps else None
        if args.action == "import-aci":
            if not args.path:
                raise SystemExit("give ACI's backend/apps folder")
            asyncio.run(_import_aci(args.path, apps))
        elif args.action == "benchmark":
            asyncio.run(_benchmark(args.path, args.embedder, args.model))
        else:
            asyncio.run(_enrich(apps, args.limit))
        return
    if args.cmd == "library":
        library(args)
        return
    if args.cmd in ("backup", "restore"):
        backup_or_restore(args)
        return
    if args.cmd == "serve":
        serve(args.host, args.port, args.open)
    elif args.cmd == "open":
        open_app()
    elif args.cmd == "migrate":
        migrate()
        print("database is up to date")
    elif args.cmd == "worker":
        from arq import run_worker

        from atlas.workers.arq_worker import WorkerSettings
        run_worker(WorkerSettings)  # type: ignore[arg-type]
    elif args.cmd == "create-admin":
        import os
        password = os.environ.pop("ATLAS_ADMIN_PASSWORD", "") or getpass.getpass("password: ")   # env for scripted setup
        asyncio.run(_create_admin(args.email, password))


if __name__ == "__main__":
    main()
