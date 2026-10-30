"""Authentication for using the Atlas service itself (not third-party app auth).

- Passwords: scrypt with a per-user salt, constant-time comparison.
- Access tokens: short-lived JWT with sub / scopes / jti; revocable by jti.
- Refresh tokens: opaque random strings, stored only as SHA-256 hashes, rotated on use.
- Device tokens: long-lived, scoped (e.g. "device:files"), revocable per device.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
import uuid
from dataclasses import dataclass, field

import jwt

from atlas.models import Principal

ACCESS_TTL_S = 15 * 60
REFRESH_TTL_S = 30 * 24 * 3600
DEFAULT_SCOPES = ["chat", "runs", "tools:read", "tools:write"]


class AuthError(Exception):
    pass


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    candidate = hash_password(password, bytes.fromhex(salt_hex)).split("$")[2]
    return hmac.compare_digest(candidate, digest_hex)


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


@dataclass
class User:
    id: str
    email: str
    password_hash: str
    scopes: list[str] = field(default_factory=lambda: list(DEFAULT_SCOPES))
    failed_logins: int = 0
    locked_until: float = 0.0


class AuthService:
    def __init__(self, secret: str | None = None) -> None:
        self.secret = secret or os.getenv("ATLAS_JWT_SECRET") or secrets.token_urlsafe(32)
        self.users: dict[str, User] = {}                 # by email
        self.refresh: dict[str, tuple[str, float]] = {}  # sha(token) -> (user_id, expiry)
        self.devices: dict[str, tuple[str, list[str]]] = {}  # sha(token) -> (user_id, scopes)
        self.revoked_jti: set[str] = set()

    # ---- accounts ----
    def register(self, email: str, password: str) -> User:
        email = email.strip().lower()
        if "@" not in email or len(password) < 10:
            raise AuthError("email must be valid and password at least 10 characters")
        if email in self.users:
            raise AuthError("account already exists")
        user = User(id=uuid.uuid4().hex[:12], email=email, password_hash=hash_password(password))
        self.users[email] = user
        return user

    def login(self, email: str, password: str) -> dict[str, str]:
        user = self.users.get(email.strip().lower())
        if user and user.locked_until > time.time():
            raise AuthError("account temporarily locked")
        if not user or not verify_password(password, user.password_hash):
            if user:
                user.failed_logins += 1
                if user.failed_logins >= 5:
                    user.locked_until, user.failed_logins = time.time() + 300, 0
            raise AuthError("invalid credentials")
        user.failed_logins = 0
        return self._issue(user)

    def _issue(self, user: User) -> dict[str, str]:
        now = int(time.time())
        access = jwt.encode({"sub": user.id, "scopes": user.scopes, "iat": now,
                             "exp": now + ACCESS_TTL_S, "jti": uuid.uuid4().hex}, self.secret, algorithm="HS256")
        refresh = secrets.token_urlsafe(32)
        self.refresh[_sha(refresh)] = (user.id, time.time() + REFRESH_TTL_S)
        return {"access_token": access, "refresh_token": refresh, "token_type": "bearer",
                "expires_in": str(ACCESS_TTL_S)}

    def rotate(self, refresh_token: str) -> dict[str, str]:
        rec = self.refresh.pop(_sha(refresh_token), None)   # single use
        if not rec or rec[1] < time.time():
            raise AuthError("invalid refresh token")
        user = next(u for u in self.users.values() if u.id == rec[0])
        return self._issue(user)

    def logout(self, access_token: str) -> None:
        claims = self._decode(access_token)
        self.revoked_jti.add(claims["jti"])

    # ---- devices (local companion) ----
    def issue_device_token(self, user_id: str, scopes: list[str]) -> str:
        token = "dev_" + secrets.token_urlsafe(32)
        self.devices[_sha(token)] = (user_id, scopes)
        return token

    def revoke_device(self, token: str) -> None:
        self.devices.pop(_sha(token), None)

    # ---- request authentication ----
    def _decode(self, token: str) -> dict:
        try:
            claims = jwt.decode(token, self.secret, algorithms=["HS256"])
        except jwt.PyJWTError as e:
            raise AuthError(f"invalid token: {e}")
        if claims.get("jti") in self.revoked_jti:
            raise AuthError("token revoked")
        return claims

    def principal(self, token: str, channel: str = "api") -> Principal:
        if token.startswith("dev_"):
            rec = self.devices.get(_sha(token))
            if not rec:
                raise AuthError("invalid device token")
            return Principal(user_id=rec[0], scopes=rec[1], channel="device")
        claims = self._decode(token)
        return Principal(user_id=claims["sub"], scopes=claims.get("scopes", []), channel=channel)


def require_scope(p: Principal, scope: str) -> None:
    if scope not in p.scopes:
        raise AuthError(f"missing scope {scope}")
