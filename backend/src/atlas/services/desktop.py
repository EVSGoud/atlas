"""Single-user (desktop) mode: one person's app on their own computer, with no accounts.

- Owner: one built-in account owns everything. An existing local database keeps its oldest admin as owner.
- Opening the app: the process makes a random launch token and writes it to `<data_dir>/launch.json`
  (readable only by this OS user). The desktop shell or `atlas open` puts it in the URL #fragment; the page
  swaps it for a normal session (cookie + access token). Each token works once, then a new one is written.
  Websites in the browser can't read the file, so they can't open a session on 127.0.0.1.
- App lock (optional): a passphrase. With one set, opening needs the passphrase instead of the launch token,
  and sessions end after `app_lock_idle_s` unused. Wrong guesses lock it for 5 minutes, as with passwords.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.config import Settings
from atlas.core.errors import BadRequest, Unauthorized
from atlas.core.security import hash_password
from atlas.domain.models import Principal
from atlas.infra.db import models as m
from atlas.infra.db.repositories import MetaRepo, TokenRepo, UserRepo
from atlas.services.auth import ADMIN_SCOPES, AuthService, check_password

OWNER_EMAIL = "owner@this-computer.local"
NO_PASSPHRASE = "!"                       # not a valid hash: nothing verifies against it


class DesktopService:
    def __init__(self, settings: Settings, auth: AuthService) -> None:
        self.settings, self.auth = settings, auth
        self.launch_file = settings.data_dir / "launch.json"
        self.url = ""                     # where the app is served; set by `atlas serve` once it knows the port
        self._token = ""

    # ------------------------------------------------------------ launching
    def new_launch_token(self) -> str:
        """Makes the next one-time token and records it with the URL for the shell / `atlas open`."""
        self._token = secrets.token_urlsafe(32)
        if self.url:
            _write_private(self.launch_file, {"url": self.url, "token": self._token, "pid": os.getpid()})
        return self._token

    def launch_url(self) -> str:
        """The address that opens the desktop app, with its one-time launch token."""
        return f"{self.url}#launch={self._token}"

    def _launch_ok(self, token: str) -> bool:
        return bool(self._token) and hmac.compare_digest(token.encode(), self._token.encode())

    # ------------------------------------------------------------ the owner
    async def owner(self, s: AsyncSession) -> m.User:
        """The computer's owner account, created on first start."""
        meta, users = MetaRepo(s), UserRepo(s)
        if (owner_id := await meta.get("owner_user_id")) and (user := await users.by_id(owner_id)):
            return user
        user = await users.first()
        if user is None:
            user = await users.create(email=OWNER_EMAIL, password_hash=NO_PASSPHRASE, role="admin",
                                      scopes=ADMIN_SCOPES, email_verified_at=time.time())
        else:                                                  # a local database from before desktop mode
            user.role, user.scopes = "admin", ADMIN_SCOPES
        await meta.put("owner_user_id", user.id)
        await s.commit()
        return user

    async def status(self, s: AsyncSession) -> dict[str, Any]:
        """Whether the app lock is on, and after how long idle it locks."""
        return {"single_user": True, "app_lock": _locked(await self.owner(s)),
                "lock_idle_minutes": self.settings.app_lock_idle_s // 60}

    async def open(self, s: AsyncSession, *, launch_token: str = "", passphrase: str = "", client: str,
                   ip: str = "", user_agent: str = "") -> dict[str, Any]:
        """Open the app: with the launch token, or the passphrase when the app lock is on. A new session for the owner."""
        owner = await self.owner(s)
        if _locked(owner):
            if not passphrase:
                raise Unauthorized("enter your passphrase to unlock Atlas", code="app_locked")
            await self.auth.check_password(s, owner, passphrase, "wrong passphrase")
            idle = self.settings.app_lock_idle_s
        else:
            if not self._launch_ok(launch_token):
                raise Unauthorized("open Atlas from the app (or run `atlas open`)", code="launch_required")
            self.new_launch_token()                              # one use each
            idle = 0
        return await self.auth.start_session(s, owner, client=client, ip=ip, user_agent=user_agent, idle_s=idle)

    # ------------------------------------------------------------ app lock
    async def set_lock(self, s: AsyncSession, p: Principal, passphrase: str | None, current: str) -> dict[str, Any]:
        """Sets, changes (passphrase) or removes (None) the lock. Changing or removing needs the current one."""
        owner = await self.owner(s)
        if p.user_id != owner.id:
            raise Unauthorized("only the owner can change the app lock")
        if _locked(owner):
            await self.auth.check_password(s, owner, current, "current passphrase is wrong")
        if passphrase is None:
            owner.password_hash = NO_PASSPHRASE
            ended = 0
        else:
            check_password(passphrase, owner.email)
            owner.password_hash = hash_password(passphrase)
            ended = await TokenRepo(s).end_sessions(owner.id, "app_lock_set", keep=p.session_id)
            if session := await TokenRepo(s).session(p.session_id):
                session.idle_s = self.settings.app_lock_idle_s   # this tab now locks after idling too
        owner.password_changed_at = time.time()
        return {"app_lock": passphrase is not None, "other_sessions_ended": ended}


def _locked(user: m.User) -> bool:
    return user.password_hash != NO_PASSPHRASE


def _write_private(path: Path, data: dict[str, Any]) -> None:
    """Atomic write, readable only by this OS user (0600; on Windows the user profile's ACL applies)."""
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def read_launch_file(data_dir: Path) -> dict[str, Any]:
    """The running app's address and launch token, from the data folder (`atlas open` uses it)."""
    try:
        return json.loads((data_dir / "launch.json").read_text(encoding="utf-8"))  # type: ignore[no-any-return]
    except (OSError, ValueError) as e:
        raise BadRequest("Atlas isn't running (no launch file); start it with `atlas serve`") from e
