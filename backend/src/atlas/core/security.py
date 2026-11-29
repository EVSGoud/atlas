"""Security primitives: credential encryption, password hashing, outbound URL checks."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import socket
from urllib.parse import urlparse

from cryptography.fernet import Fernet, InvalidToken

from atlas.core.errors import BadRequest


# ---------------------------------------------------------------- credentials at rest
class Cipher:
    """Encrypts what shouldn't sit readable in the database: provider API keys, connection tokens, and through
    SealedText everything people say and tools return."""

    def __init__(self, key: str) -> None:
        self._f = Fernet(key.encode())

    def encrypt(self, plaintext: str) -> str:
        """Encrypt text with the app's key (Fernet)."""
        return self._f.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        """Decrypt text encrypted with the app's key; ValueError if the key is wrong."""
        try:
            return self._f.decrypt(token.encode()).decode()
        except InvalidToken as e:
            raise ValueError("credential could not be decrypted (wrong ATLAS_ENCRYPTION_KEY?)") from e


def mask(secret: str) -> str:
    """A secret shown safely: its first three and last four characters, or dots for a short one."""
    return "" if not secret else f"{secret[:3]}…{secret[-4:]}" if len(secret) > 10 else "••••"


# ---------------------------------------------------------------- passwords
def hash_password(password: str, salt: bytes | None = None) -> str:
    """A password hash (scrypt, with a random salt), stored as scrypt$salt$digest."""
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Whether a password matches its stored hash."""
    try:
        _, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    candidate = hash_password(password, bytes.fromhex(salt_hex)).split("$")[2]
    return hmac.compare_digest(candidate, digest_hex)


def sha256(s: str) -> str:
    """The SHA-256 of text, in hex (tokens are stored this way, never as they are)."""
    return hashlib.sha256(s.encode()).hexdigest()


# ---------------------------------------------------------------- outbound URLs (SSRF)
_BLOCKED_HOSTS = {"metadata.google.internal", "metadata", "instance-data"}


def check_outbound_url(url: str, *, allow_private: bool) -> str:
    """Validate a user-supplied URL (LLM endpoint, MCP server) before we call it.

    Cloud mode (allow_private=False): https only, and the host must not resolve to a
    loopback, private, link-local or reserved address (blocks reaching our own network
    or cloud metadata). Local mode allows http://localhost so Ollama/LM Studio work.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise BadRequest("URL must be http(s) with a host")
    host = parsed.hostname.lower()
    if allow_private:
        return url
    if parsed.scheme != "https":
        raise BadRequest("only https URLs are allowed")
    if host in _BLOCKED_HOSTS or host.endswith(".internal") or host == "localhost":
        raise BadRequest("this host is not allowed")
    try:
        infos = socket.getaddrinfo(host, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise BadRequest(f"cannot resolve {host}") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast \
                or ip.is_unspecified:
            raise BadRequest("URL resolves to a private or reserved address")
    return url
