"""Authentication for the Atlas service itself (not third-party app auth).

- Passwords: scrypt + per-user salt, constant-time compare, lockout after 5 failures.
- Access tokens: short-lived JWT (sub, role, scopes, jti); revocable by jti.
- Refresh tokens: opaque, stored only as SHA-256, single use (rotated).
- Device tokens: for the local companion / CLI, scoped, revocable.
The first account created on a fresh install becomes admin.
"""
from __future__ import annotations

import secrets
import time
import uuid
from typing import Any

import jwt
from sqlalchemy.ext.asyncio import AsyncSession

from atlas.core.config import Settings
from atlas.core.errors import BadRequest, Conflict, Forbidden, Unauthorized
from atlas.core.security import hash_password, sha256, verify_password
from atlas.domain.models import Principal
from atlas.infra.db.repositories import TokenRepo, UserRepo

USER_SCOPES = ["chat", "runs", "tools:read", "tools:write", "settings"]
ADMIN_SCOPES = USER_SCOPES + ["admin"]


class AuthService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.secret = settings.secret_key

    async def register(self, s: AsyncSession, email: str, password: str) -> dict[str, Any]:
        email = email.strip().lower()
        if "@" not in email or len(password) < 10:
            raise BadRequest("email must be valid and password at least 10 characters")
        users = UserRepo(s)
        first = await users.count() == 0
        if not first and not self.settings.open_registration:
            raise Forbidden("registration is closed")
        if await users.by_email(email):
            raise Conflict("account already exists")
        role = "admin" if first else "user"
        user = await users.create(email=email, password_hash=hash_password(password), role=role,
                                  scopes=ADMIN_SCOPES if first else USER_SCOPES)
        return {"user_id": user.id, "role": role}

    async def login(self, s: AsyncSession, email: str, password: str) -> dict[str, Any]:
        user = await UserRepo(s).by_email(email.strip().lower())
        if user and user.locked_until > time.time():
            raise Unauthorized("account temporarily locked")
        if not user or not verify_password(password, user.password_hash):
            if user:
                user.failed_logins += 1
                if user.failed_logins >= 5:
                    user.locked_until, user.failed_logins = time.time() + 300, 0
                await s.commit()
            raise Unauthorized("invalid credentials")
        user.failed_logins = 0
        return await self._issue(s, user.id, user.role, list(user.scopes))

    async def _issue(self, s: AsyncSession, user_id: str, role: str, scopes: list[str]) -> dict[str, Any]:
        now = int(time.time())
        access = jwt.encode({"sub": user_id, "role": role, "scopes": scopes, "iat": now,
                             "exp": now + self.settings.access_token_ttl_s, "jti": uuid.uuid4().hex},
                            self.secret, algorithm="HS256")
        refresh = secrets.token_urlsafe(32)
        await TokenRepo(s).add_refresh(sha256(refresh), user_id, time.time() + self.settings.refresh_token_ttl_s)
        return {"access_token": access, "refresh_token": refresh, "token_type": "bearer",
                "expires_in": self.settings.access_token_ttl_s}

    async def refresh(self, s: AsyncSession, refresh_token: str) -> dict[str, Any]:
        row = await TokenRepo(s).pop_refresh(sha256(refresh_token))        # single use
        if not row or row.expires_at < time.time():
            raise Unauthorized("invalid refresh token")
        user = await UserRepo(s).by_id(row.user_id)
        if user is None:
            raise Unauthorized("account no longer exists")
        return await self._issue(s, user.id, user.role, list(user.scopes))

    async def logout(self, s: AsyncSession, access_token: str) -> None:
        claims = self._decode(access_token)
        await TokenRepo(s).revoke(claims["jti"], claims["exp"])

    async def issue_device_token(self, s: AsyncSession, user_id: str, name: str, scopes: list[str]) -> str:
        allowed = {"device:files", "chat", "runs"}
        if not set(scopes) <= allowed:
            raise BadRequest(f"device scopes must be within {sorted(allowed)}")
        token = "dev_" + secrets.token_urlsafe(32)
        await TokenRepo(s).add_device(sha256(token), user_id, name, scopes)
        return token

    def _decode(self, token: str) -> dict[str, Any]:
        try:
            return jwt.decode(token, self.secret, algorithms=["HS256"])  # type: ignore[no-any-return]
        except jwt.PyJWTError as e:
            raise Unauthorized(f"invalid token: {e}") from e

    async def principal(self, s: AsyncSession, token: str, channel: str = "api") -> Principal:
        if token.startswith("dev_"):
            dev = await TokenRepo(s).device(sha256(token))
            if not dev:
                raise Unauthorized("invalid device token")
            return Principal(user_id=dev.user_id, scopes=list(dev.scopes), channel="device")
        claims = self._decode(token)
        if await TokenRepo(s).is_revoked(claims["jti"]):
            raise Unauthorized("token revoked")
        return Principal(user_id=claims["sub"], scopes=claims.get("scopes", []), channel=channel)


def require_scope(p: Principal, scope: str) -> None:
    if scope not in p.scopes:
        raise Forbidden(f"missing scope {scope}")
