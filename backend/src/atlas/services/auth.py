"""Authentication for the Atlas service itself (not third-party app auth).

- Passwords: scrypt + per-user salt, constant-time compare, lockout after 5 failures. Unknown
  emails cost the same time as wrong passwords, and sign-up/reset never reveal whether an email
  has an account when verification is on.
- Sessions: each sign-in (a browser or an app) is a row. Access tokens are short-lived JWTs that
  carry the session id, so ending a session ends its access tokens immediately.
- Refresh tokens: opaque, stored only as SHA-256, single use. Presenting one that was already used
  (after a short grace for two tabs refreshing at once) means it was copied: the session is ended.
- Email links: verification and password reset, single use, stored as hashes, sent by the worker.
- Device tokens: for the desktop companion / CLI; scoped, listed and revocable.
- Single-user (desktop) mode replaces sign-up and passwords with a launch token: see services/desktop.py.
- Signing keys rotate: tokens signed with ATLAS_PREVIOUS_SECRET_KEYS are still accepted.
"""
from __future__ import annotations

import re
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import Any

import jwt
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.config import Settings
from atlas.core.errors import BadRequest, Conflict, Forbidden, NotFound, Unauthorized
from atlas.core.logging import get_logger
from atlas.core.security import hash_password, sha256, verify_password
from atlas.domain.models import Principal
from atlas.infra.db import models as m
from atlas.infra.db.repositories import TokenRepo, UserRepo
from atlas.infra.email import Email

log = get_logger("atlas.auth")

USER_SCOPES = ["chat", "runs", "tools:read", "tools:write", "settings"]
ADMIN_SCOPES = USER_SCOPES + ["admin"]
DEVICE_SCOPES = {"device:files", "chat", "runs"}
ISSUER, AUDIENCE = "atlas", "atlas-api"
REFRESH_GRACE_S = 20                  # two tabs refreshing with the same token at once is not theft
SESSION_MAX_AGE_S = 90 * 24 * 3600    # signed in at most this long, however active
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_COMMON = {"password123", "password1234", "1234567890", "12345678910", "qwertyuiop", "qwerty12345",
           "iloveyou123", "abcdefghij", "abc1234567", "letmein1234", "welcome123", "administrator",
           "passw0rd123", "0123456789", "1q2w3e4r5t", "qwertyuiop123", "football123", "monkey12345"}
_DUMMY_HASH = hash_password("timing-equaliser-not-a-real-password")


def check_password(password: str, email: str) -> None:
    """Refuse a password that's too short, too long, or too easy to guess (common, repetitive, or the email itself)."""
    if not 10 <= len(password) <= 200:
        raise BadRequest("password must be 10 to 200 characters")
    p = password.lower()
    if p in _COMMON or len(set(p)) < 4 or p == email.lower() or p == email.split("@")[0].lower():
        raise BadRequest("password is too easy to guess")


class AuthService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.secret = settings.secret_key
        self.keys = [settings.secret_key, *settings.previous_secret_keys]
        # set by the container: queues an email for the worker (sending inline would make
        # "account exists" measurably slower than "no account")
        self.outbox: Callable[[Email], Awaitable[None]] | None = None

    # ------------------------------------------------------------ sign-up and email links
    async def register(self, s: AsyncSession, email: str, password: str) -> dict[str, Any]:
        """Create an account and send the email confirmation link. The first account is the admin when the server allows
        it (first_user_admin); later ones need open registration."""
        email = email.strip().lower()
        if not _EMAIL.match(email):
            raise BadRequest("enter a valid email address")
        check_password(password, email)
        users = UserRepo(s)
        first = await users.count() == 0
        admin = first and bool(self.settings.first_user_admin)
        if not admin and not self.settings.open_registration:
            raise Forbidden("registration is closed")
        verify = bool(self.settings.require_email_verification)
        if existing := await users.by_email(email):
            if not verify:
                raise Conflict("account already exists")
            await self._mail(existing.email, "You already have an Atlas account",
                             "Someone (hopefully you) tried to create an Atlas account with this email.\n"
                             f"You already have one. Sign in, or reset your password here:\n"
                             f"{self._link('')}#forgot\n")
            return {"status": "verification_sent"}
        user = await users.create(email=email, password_hash=hash_password(password),
                                  role="admin" if admin else "user", scopes=ADMIN_SCOPES if admin else USER_SCOPES,
                                  email_verified_at=None if verify else time.time())
        if verify:
            await self._send_verification(s, user)
            return {"status": "verification_sent"}
        return {"user_id": user.id, "role": user.role, "status": "active"}

    async def create_admin(self, s: AsyncSession, email: str, password: str) -> dict[str, Any]:
        """From the terminal (`atlas create-admin`): verified, admin, ignores closed registration."""
        email = email.strip().lower()
        if not _EMAIL.match(email):
            raise BadRequest("enter a valid email address")
        check_password(password, email)
        users = UserRepo(s)
        if user := await users.by_email(email):
            user.role, user.scopes = "admin", ADMIN_SCOPES
            user.email_verified_at = user.email_verified_at or time.time()
            return {"user_id": user.id, "role": "admin", "status": "promoted"}
        user = await users.create(email=email, password_hash=hash_password(password), role="admin",
                                  scopes=ADMIN_SCOPES, email_verified_at=time.time())
        return {"user_id": user.id, "role": "admin", "status": "created"}

    async def resend_verification(self, s: AsyncSession, email: str) -> None:
        """Send a new confirmation link, if the account exists and isn't confirmed yet. Says nothing either way."""
        user = await UserRepo(s).by_email(email.strip().lower())
        if user and user.email_verified_at is None:
            await self._send_verification(s, user)

    async def verify_email(self, s: AsyncSession, token: str) -> dict[str, Any]:
        """Confirm an email address with the single-use token from the link."""
        row = await TokenRepo(s).use_email_token(sha256(token), "verify")
        user = await UserRepo(s).by_id(row.user_id) if row else None
        if user is None:
            raise BadRequest("this link is invalid or has expired; request a new one", code="invalid_link")
        user.email_verified_at = user.email_verified_at or time.time()
        return {"status": "verified", "email": user.email}

    async def forgot_password(self, s: AsyncSession, email: str) -> None:
        """Email a password reset link, if the account exists. Says nothing either way."""
        user = await UserRepo(s).by_email(email.strip().lower())
        if user is None:
            return
        token = secrets.token_urlsafe(32)
        await TokenRepo(s).add_email_token(sha256(token), user.id, "reset", time.time() + self.settings.reset_token_ttl_s)
        minutes = self.settings.reset_token_ttl_s // 60
        await self._mail(user.email, "Reset your Atlas password",
                         f"Use this link to choose a new password. It works once, for {minutes} minutes:\n"
                         f"{self._link('reset', token)}\n\nIf you didn't ask for this, ignore this email; "
                         "your password stays the same.\n")

    async def reset_password(self, s: AsyncSession, token: str, password: str) -> dict[str, Any]:
        """Set a new password with the single-use reset token, and end every session."""
        row = await TokenRepo(s).use_email_token(sha256(token), "reset")
        user = await UserRepo(s).by_id(row.user_id) if row else None
        if user is None:
            raise BadRequest("this link is invalid or has expired; request a new one", code="invalid_link")
        check_password(password, user.email)
        self._set_password(user, password)
        user.email_verified_at = user.email_verified_at or time.time()   # they just proved the inbox is theirs
        user.failed_logins, user.locked_until = 0, 0.0
        tokens = TokenRepo(s)
        await tokens.end_sessions(user.id, "password_reset")             # whoever had the old password is out
        await tokens.revoke_devices(user.id)
        await self._mail(user.email, "Your Atlas password was changed",
                         "Your password was reset and every device was signed out.\n"
                         "If this wasn't you, reset it again right away and contact your administrator.\n")
        return {"status": "password_reset"}

    # ------------------------------------------------------------ sign-in, refresh, sign-out
    async def login(self, s: AsyncSession, email: str, password: str, *, client: str = "app",
                    ip: str = "", user_agent: str = "") -> dict[str, Any]:
        """Sign in with email and password: a new session with an access token and a refresh token."""
        user = await UserRepo(s).by_email(email.strip().lower())
        await self.check_password(s, user, password, "invalid email or password")
        assert user is not None
        if self.settings.require_email_verification and user.email_verified_at is None:
            raise Forbidden("confirm your email first; we sent you a link", code="email_not_verified")
        return await self.start_session(s, user, client=client, ip=ip, user_agent=user_agent)

    async def check_password(self, s: AsyncSession, user: m.User | None, password: str, wrong: str) -> None:
        """Constant-time check with lockout: 5 wrong guesses lock the account for 5 minutes."""
        if user and user.locked_until > time.time():
            raise Unauthorized("temporarily locked after too many wrong attempts; try again in a few minutes")
        if not verify_password(password, user.password_hash if user else _DUMMY_HASH) or user is None:
            if user:
                user.failed_logins += 1
                if user.failed_logins >= 5:
                    user.locked_until, user.failed_logins = time.time() + 300, 0
                await s.commit()
            raise Unauthorized(wrong)
        user.failed_logins = 0

    async def start_session(self, s: AsyncSession, user: m.User, *, client: str, ip: str = "", user_agent: str = "",
                            idle_s: int = 0) -> dict[str, Any]:
        """A new signed-in session and its first tokens. `idle_s` ends it after that long unused."""
        session = await TokenRepo(s).add_session(user.id, client=client, ip=ip[:64], user_agent=user_agent[:300],
                                                 idle_s=idle_s, expires_at=time.time() + self._ttl(idle_s))
        return await self._issue(s, user, session)

    async def refresh(self, s: AsyncSession, refresh_token: str, *, ip: str = "", user_agent: str = "") -> dict[str, Any]:
        """Swap a refresh token for new tokens. Each works once: one used again after a short grace period ends its
        session, since it must have been copied."""
        tokens, now, h = TokenRepo(s), time.time(), sha256(refresh_token)
        row = await tokens.refresh_token(h)
        session = await tokens.session(row.session_id) if row else None
        if row is None or session is None or not _alive(session, now):
            raise Unauthorized("session ended; sign in again", code="session_ended")
        if row.used_at is not None or not await tokens.use_refresh(h, now):
            if row.used_at is not None and now - row.used_at > REFRESH_GRACE_S:
                await tokens.end_sessions(row.user_id, "refresh_reuse", session_id=session.id)
                await s.commit()
                log.warning("refresh token reused; ended session %s of user %s", session.id, row.user_id)
                raise Unauthorized("session ended; sign in again", code="session_ended")
            raise Unauthorized("refresh already in progress; retry", code="refresh_race")
        if row.expires_at < now:
            raise Unauthorized("session ended; sign in again", code="session_ended")
        user = await UserRepo(s).by_id(row.user_id)
        if user is None:
            raise Unauthorized("account no longer exists")
        session.last_used_at = now
        session.expires_at = min(session.created_at + SESSION_MAX_AGE_S, now + self._ttl(session.idle_s))
        session.ip, session.user_agent = (ip or session.ip)[:64], (user_agent or session.user_agent)[:300]
        return await self._issue(s, user, session)

    async def logout(self, s: AsyncSession, *, access_token: str | None = None,
                     refresh_token: str | None = None) -> None:
        """Ends the session the token belongs to. Either token is enough, and an expired access
        token still identifies its session."""
        tokens = TokenRepo(s)
        if refresh_token and (row := await tokens.refresh_token(sha256(refresh_token))):
            await tokens.end_sessions(row.user_id, "signed_out", session_id=row.session_id)
        if access_token and not access_token.startswith("dev_"):
            try:
                claims = self._decode(access_token, verify_exp=False)
            except Unauthorized:
                return
            if claims.get("sid"):
                await tokens.end_sessions(claims["sub"], "signed_out", session_id=claims["sid"])

    async def logout_all(self, s: AsyncSession, p: Principal, *, keep_current: bool = False) -> int:
        """End every session of this account, optionally keeping the current one."""
        return await TokenRepo(s).end_sessions(p.user_id, "signed_out_everywhere",
                                               keep=p.session_id if keep_current else None)

    async def sessions(self, s: AsyncSession, p: Principal) -> list[dict[str, Any]]:
        """Where this account is signed in: client, browser, address, and when each was last used."""
        return [{"id": x.id, "client": x.client, "user_agent": x.user_agent, "ip": x.ip, "created_at": x.created_at,
                 "last_used_at": x.last_used_at, "expires_at": x.expires_at, "current": x.id == p.session_id}
                for x in await TokenRepo(s).sessions(p.user_id)]

    async def end_session(self, s: AsyncSession, p: Principal, session_id: str) -> None:
        """Sign one of this account's sessions out."""
        if not await TokenRepo(s).end_sessions(p.user_id, "revoked", session_id=session_id):
            raise NotFound("session not found")

    async def change_password(self, s: AsyncSession, p: Principal, current: str, new: str) -> dict[str, Any]:
        """Change the password, given the current one; other sessions are signed out."""
        user = await UserRepo(s).by_id(p.user_id)
        if user is None or not verify_password(current, user.password_hash):
            raise Unauthorized("current password is wrong")
        check_password(new, user.email)
        self._set_password(user, new)
        ended = await TokenRepo(s).end_sessions(user.id, "password_changed", keep=p.session_id)
        await self._mail(user.email, "Your Atlas password was changed",
                         "Your password was changed, and your other sessions were signed out.\n"
                         f"If this wasn't you, reset it now: {self._link('')}#forgot\n")
        return {"status": "password_changed", "other_sessions_ended": ended}

    async def me(self, s: AsyncSession, p: Principal) -> dict[str, Any]:
        """The signed-in account: email, role, scopes and whether the email is confirmed."""
        user = await UserRepo(s).by_id(p.user_id)
        if user is None:
            raise Unauthorized("account no longer exists")
        return {"user_id": user.id, "email": user.email, "role": user.role, "scopes": list(user.scopes),
                "email_verified": user.email_verified_at is not None, "created_at": user.created_at,
                "mode": self.settings.mode, "single_user": bool(self.settings.single_user)}

    # ------------------------------------------------------------ device tokens
    async def issue_device_token(self, s: AsyncSession, user_id: str, name: str, scopes: list[str]) -> dict[str, str]:
        """A long-lived token for a device or script, limited to the device scopes. Shown once."""
        if not set(scopes) <= DEVICE_SCOPES:
            raise BadRequest(f"device scopes must be within {sorted(DEVICE_SCOPES)}")
        token = "dev_" + secrets.token_urlsafe(32)
        row = await TokenRepo(s).add_device(sha256(token), user_id, name, scopes)
        return {"id": row.id, "device_token": token}

    async def devices(self, s: AsyncSession, p: Principal) -> list[dict[str, Any]]:
        """The device tokens this account has issued."""
        return [{"id": d.id, "name": d.name, "scopes": list(d.scopes), "created_at": d.created_at,
                 "last_used_at": d.last_used_at} for d in await TokenRepo(s).devices(p.user_id)]

    async def revoke_device(self, s: AsyncSession, p: Principal, device_id: str) -> None:
        """Revoke one of this account's device tokens."""
        if not await TokenRepo(s).revoke_devices(p.user_id, device_id):
            raise NotFound("device not found")

    # ------------------------------------------------------------ every request
    async def principal(self, s: AsyncSession, token: str, channel: str = "api") -> Principal:
        """Who a token belongs to: an access token (its session must still be alive) or a device token."""
        tokens = TokenRepo(s)
        if token.startswith("dev_"):
            dev = await tokens.device(sha256(token))
            if not dev:
                raise Unauthorized("invalid device token")
            if (dev.last_used_at or 0) < time.time() - 60:             # one write a minute at most
                dev.last_used_at = time.time()
                await s.commit()
            return Principal(user_id=dev.user_id, scopes=list(dev.scopes), channel="device")
        claims = self._decode(token)
        session = await tokens.session(claims.get("sid", ""))
        if session is None or not _alive(session, time.time()) or session.user_id != claims["sub"]:
            raise Unauthorized("session ended; sign in again", code="session_ended")
        return Principal(user_id=claims["sub"], scopes=claims.get("scopes", []), channel=channel,
                         session_id=session.id)

    # ------------------------------------------------------------ internals
    async def _issue(self, s: AsyncSession, user: m.User, session: m.AuthSession) -> dict[str, Any]:
        now = int(time.time())
        access = jwt.encode({"sub": user.id, "sid": session.id, "role": user.role, "scopes": list(user.scopes),
                             "iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + self.settings.access_token_ttl_s,
                             "jti": secrets.token_hex(16)}, self.secret, algorithm="HS256")
        refresh = secrets.token_urlsafe(32)
        await TokenRepo(s).add_refresh(sha256(refresh), session.id, user.id, session.expires_at)
        return {"access_token": access, "refresh_token": refresh, "token_type": "bearer",
                "expires_in": self.settings.access_token_ttl_s, "session_id": session.id}

    def _decode(self, token: str, *, verify_exp: bool = True) -> dict[str, Any]:
        err: Exception | None = None
        for key in self.keys:
            try:
                return jwt.decode(token, key, algorithms=["HS256"], audience=AUDIENCE, issuer=ISSUER,  # type: ignore[no-any-return]
                                  options={"verify_exp": verify_exp, "require": ["sub", "sid", "exp"]})
            except jwt.InvalidSignatureError as e:
                err = e                                    # maybe signed with a previous key
            except jwt.ExpiredSignatureError as e:
                raise Unauthorized("access token expired", code="token_expired") from e
            except jwt.PyJWTError as e:
                raise Unauthorized(f"invalid token: {e}") from e
        raise Unauthorized(f"invalid token: {err}")

    def _ttl(self, idle_s: int) -> int:
        return idle_s or self.settings.refresh_token_ttl_s

    def _set_password(self, user: m.User, password: str) -> None:
        user.password_hash = hash_password(password)
        user.password_changed_at = time.time()

    async def _send_verification(self, s: AsyncSession, user: m.User) -> None:
        token = secrets.token_urlsafe(32)
        await TokenRepo(s).add_email_token(sha256(token), user.id, "verify", time.time() + self.settings.email_token_ttl_s)
        await self._mail(user.email, "Confirm your email for Atlas",
                         f"Welcome to Atlas. Confirm this is your email address:\n{self._link('verify', token)}\n\n"
                         "If you didn't create an account, ignore this email.\n")

    def _link(self, kind: str, token: str = "") -> str:
        # the token goes in the #fragment, which browsers never send to servers or put in Referer headers
        base = self.settings.web_url.rstrip("/") + "/"
        return f"{base}#{kind}={token}" if kind else base

    async def _mail(self, to: str, subject: str, text: str) -> None:
        if self.outbox is None:
            log.warning("no outbox configured; email to %s dropped: %s", to, subject)
            return
        await self.outbox(Email(to=to, subject=subject, text=text))


def _alive(session: m.AuthSession, now: float) -> bool:
    return session.revoked_at is None and session.expires_at > now


def require_scope(p: Principal, scope: str) -> None:
    """Raise Forbidden unless the caller's token carries `scope`."""
    if scope not in p.scopes:
        raise Forbidden(f"missing scope {scope}")
