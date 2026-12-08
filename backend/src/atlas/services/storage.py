"""How much room Atlas takes on this computer, and keeping it inside the limit the person sets.

Everything Atlas keeps lives in its data folder (~/.atlas): the database, the file library's index, logs. Left
alone it only grows, so a clean-up runs at startup and every hour:

- finished runs older than `details_days` keep what their chat shows (request, plan, reply) and lose the rest:
  stored tool results, the step-by-step trace, undo;
- chats untouched for `chats_days` are removed (0: kept forever, the default);
- audit entries older than `audit_days` are removed (0: kept forever);
- a local MCP server's log is cut back to its last `log_mb`;
- finished sign-in attempts and expired sign-in tokens go.

The limit (`limit_mb`) counts the whole data folder. Past 80% the app warns. Past 90% the clean-up also clears the
details of every finished run, the cheapest thing to lose. Full (the limit reached, or less than `min_free_mb`
left on the disk): no new requests start and file indexing pauses, until there's room again. Runs already working
finish; nothing a person made (a chat, a memory, a file) is removed to make room. Settings are app-wide (one
computer, one data folder), kept in app_meta, and only the owner or an admin changes them."""
from __future__ import annotations

import asyncio
import json
import shutil
import time
from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.config import Settings
from atlas.core.errors import BadRequest, StorageFull
from atlas.core.logging import get_logger
from atlas.infra.db.repositories import AuditTrail, Housekeeping, MetaRepo, RunRepo, SessionRepo, TokenRepo
from atlas.infra.db.session import Database

log = get_logger("atlas.storage")
DAY = 24 * 3600
MB = 1024 * 1024
KEY = "storage"
WARN_AT, CLEAR_AT = 0.8, 0.9          # share of the limit: warn, then clear every finished run's details
TIDY_S = 3600                         # how often the clean-up runs
FRESH_S = 60                          # how long a measurement is trusted before a request measures again
LIMITS = {"limit_mb": (256, 1_048_576), "min_free_mb": (0, 102_400), "details_days": (1, 3650),
          "chats_days": (0, 3650), "audit_days": (0, 3650), "log_mb": (1, 500)}


@dataclass
class StorageSettings:
    limit_mb: int = 2048          # the most Atlas's data folder may take
    min_free_mb: int = 1024       # stop before the disk itself has less than this free
    details_days: int = 30        # finished runs keep undo, the trace and their stored results this long
    chats_days: int = 0           # remove chats untouched this long (0: keep forever)
    audit_days: int = 365         # keep the audit log this long (0: forever)
    log_mb: int = 5               # each local MCP server's log is cut back to this


class StorageService:
    def __init__(self, settings: Settings, db: Database, library: Any = None) -> None:
        self.settings = settings
        self.db = db
        self.library = library               # the file library's manager, when the library plugin is loaded
        self._usage: dict[str, Any] | None = None
        self._measured_at = 0.0

    # ------------------------------------------------------------ settings
    async def get(self, s: AsyncSession) -> StorageSettings:
        """The saved settings over the defaults."""
        out = StorageSettings()
        raw = await MetaRepo(s).get(KEY)
        try:
            saved = json.loads(raw) if raw else {}
        except ValueError:
            saved = {}
        for k, v in saved.items():
            if k in LIMITS and isinstance(v, int):
                setattr(out, k, v)
        return out

    async def put(self, s: AsyncSession, changes: dict[str, Any]) -> StorageSettings:
        """Change some settings, each checked against its allowed range; the rest stay."""
        current = await self.get(s)
        for k, v in changes.items():
            if v is None:
                continue
            if k not in LIMITS:
                raise BadRequest(f"there's no storage setting called {k}")
            lo, hi = LIMITS[k]
            if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                raise BadRequest(f"{k} must be a whole number from {lo:,} to {hi:,}")
            setattr(current, k, v)
        await MetaRepo(s).put(KEY, json.dumps(asdict(current), separators=(",", ":")))
        await s.commit()
        self._usage = None                     # a new limit changes the state at once
        return current

    # ------------------------------------------------------------ measuring
    def _files(self) -> dict[str, int]:
        """Bytes in the data folder: the database, the library's index, logs, and everything else."""
        out = {"database": 0, "library": 0, "logs": 0, "other": 0}
        root = self.settings.data_dir
        if not root.is_dir():
            return out
        for p in root.rglob("*"):
            try:
                if not p.is_file() or p.is_symlink():
                    continue
                size = p.stat().st_size
            except OSError:
                continue
            rel = p.relative_to(root)
            if rel.parts[0] == "logs":
                out["logs"] += size
            elif len(rel.parts) == 1 and p.name.startswith("atlas.db"):
                out["database"] += size
            elif len(rel.parts) == 1 and p.name.startswith("library.db"):
                out["library"] += size
            else:
                out["other"] += size
        return out

    def _state(self, used: int, limit: int, free: int, min_free: int) -> str:
        if used >= limit or free < min_free:
            return "full"
        return "warn" if used >= WARN_AT * limit else "ok"

    async def measure(self, s: AsyncSession, cfg: StorageSettings | None = None) -> dict[str, Any]:
        """Where the room goes, against the limit, and whether Atlas is ok, near the limit, or full."""
        cfg = cfg or await self.get(s)
        files = await asyncio.to_thread(self._files)
        used = sum(files.values())
        limit = cfg.limit_mb * MB
        free = shutil.disk_usage(self.settings.data_dir).free
        usage = {"used": used, "limit": limit, "disk_free": free, "files": files,
                 "inside_database": await Housekeeping(s).sizes(),
                 "min_free": cfg.min_free_mb * MB, "share": round(used / limit, 3) if limit else 0.0,
                 "state": self._state(used, limit, free, cfg.min_free_mb * MB),
                 "folder": str(self.settings.data_dir), "measured_at": time.time()}
        self._usage, self._measured_at = usage, time.monotonic()
        return usage

    async def check_room(self) -> None:
        """Before a new request: refuse it while storage is full (measured at most a minute ago)."""
        if self._usage is None or time.monotonic() - self._measured_at > FRESH_S:
            async with self.db.session() as s:
                await self.measure(s)
        assert self._usage is not None
        if self._usage["state"] == "full":
            u = self._usage
            why = ("the disk is almost full" if u["disk_free"] < u["min_free"]
                   else f"Atlas's data has reached its {u['limit'] // MB:,} MB limit")
            raise StorageFull(f"Atlas has paused new requests: {why}. Free some space in Settings → Storage "
                              "(Clean up now, or a higher limit), then try again.")

    # ------------------------------------------------------------ cleaning
    async def tidy(self, *, now: float | None = None) -> dict[str, Any]:
        """One clean-up pass, then a fresh measurement; pauses or resumes file indexing to match."""
        now = now or time.time()
        done: dict[str, int] = {}
        async with self.db.session() as s:
            cfg = await self.get(s)
            house = Housekeeping(s)
            done["runs_slimmed"] = await house.slim_runs(now - cfg.details_days * DAY)
            removed = 0
            if cfg.chats_days:
                for user_id, chat_id in await house.old_chats(now - cfg.chats_days * DAY):
                    await AuditTrail(s, user_id).add(None, chat_id, [{"event": "conversation_expired",
                                                                      "after_days": cfg.chats_days}])
                    await RunRepo(s, user_id).delete_session(chat_id)
                    await SessionRepo(s, user_id).delete(chat_id)
                    removed += 1
            done["chats_removed"] = removed
            done["audit_removed"] = await house.drop_audit(now - cfg.audit_days * DAY) if cfg.audit_days else 0
            done["sign_ins_removed"] = await house.drop_sign_in_attempts(now - DAY)
            await TokenRepo(s).purge_expired(now - DAY)
            await s.commit()
            usage = await self.measure(s, cfg)
            if usage["share"] >= CLEAR_AT:      # close to the limit: every finished run's details, oldest first
                while (n := await house.slim_runs(now + 1)) > 0:
                    done["runs_slimmed"] += n
                    await s.commit()
        done["log_bytes_cut"] = await asyncio.to_thread(self._cut_logs, cfg.log_mb * MB)
        if any(done.values()):
            await self._compact()
        async with self.db.session() as s:
            usage = await self.measure(s, cfg)
            await self._library_follows(s, usage["state"])
        if any(done.values()):
            log.info("storage clean-up: %s; now %s of %s MB", done, usage["used"] // MB, usage["limit"] // MB)
        return {"cleaned": done, **usage}

    def _cut_logs(self, keep: int) -> int:
        """Cut each log longer than `keep` bytes back to its last `keep` bytes, from the start of a line."""
        cut = 0
        logs = self.settings.data_dir / "logs"
        if not logs.is_dir():
            return 0
        for p in logs.rglob("*.log"):
            try:
                size = p.stat().st_size
                if size <= keep:
                    continue
                with p.open("rb") as f:
                    f.seek(size - keep)
                    tail = f.read()
                start = tail.find(b"\n") + 1
                p.write_bytes(b"[earlier lines removed to keep this log small]\n" + tail[start:])
                cut += size - (len(tail) - start)
            except OSError:
                continue
        return cut

    async def _compact(self) -> None:
        """Give freed space back to the disk: fold the write-ahead log in, and rewrite the file when much is free."""
        try:
            async with self.db.engine.connect() as conn:
                conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
                await conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
                pages = (await conn.exec_driver_sql("PRAGMA page_count")).scalar_one()
                free = (await conn.exec_driver_sql("PRAGMA freelist_count")).scalar_one()
                if pages and free / pages > 0.2:
                    await conn.exec_driver_sql("VACUUM")
                    await conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception as e:  # noqa: BLE001  (busy: the next pass tries again)
            log.warning("couldn't compact the database: %s", e)

    async def _library_follows(self, s: AsyncSession, state: str) -> None:
        """Full: pause file indexing (remembering it was storage that paused it). Room again: resume it, unless the
        person had paused it themselves."""
        lib = self.library
        if lib is None or getattr(lib, "unavailable", None):
            return
        meta = MetaRepo(s)
        paused_by_us = await meta.get("storage:paused_library") == "1"
        if state == "full" and not paused_by_us and not lib.runner.paused:
            lib.runner.pause()
            await meta.put("storage:paused_library", "1")
        elif state != "full" and paused_by_us:
            lib.runner.resume()
            await meta.put("storage:paused_library", "0")
        await s.commit()

    async def keep_tidy(self) -> None:
        """Clean up at startup and every hour, for as long as the app runs."""
        while True:
            try:
                await self.tidy()
            except Exception:  # noqa: BLE001  (a failed pass must not stop the next one)
                log.exception("storage clean-up failed")
            await asyncio.sleep(TIDY_S)

    def view(self, cfg: StorageSettings, usage: dict[str, Any]) -> dict[str, Any]:
        """What the Storage settings show: the settings, their defaults and ranges, and the measurement."""
        return {"settings": asdict(cfg), "defaults": asdict(StorageSettings()),
                "limits": {k: list(v) for k, v in LIMITS.items()}, "usage": usage}
