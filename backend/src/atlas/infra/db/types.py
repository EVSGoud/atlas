"""Column types that work on both SQLite (local) and Postgres (cloud)."""
from __future__ import annotations

import json
from typing import Any

import numpy as np
from sqlalchemy import LargeBinary, Text
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator, TypeEngine

SEALED = "enc1:"
UNREADABLE = "[can't be read: the encryption key has changed]"


class SealedText(TypeDecorator[str]):
    """Text encrypted in the database and plain in Python. Database.__init__ puts the cipher on the dialect, so each
    engine uses its own key. A value without the prefix is from before encryption: it reads as it is, and
    seal_existing() encrypts it at startup. A value that can't be decrypted reads as a placeholder: losing the key
    shouldn't stop the app from starting."""

    impl = Text
    cache_ok = True

    def _dumps(self, value: Any) -> str:
        return str(value)

    def _loads(self, text: str) -> Any:
        return text

    def _unreadable(self) -> Any:
        return UNREADABLE

    def process_bind_param(self, value: Any, dialect: Dialect) -> Any:
        """Encrypt a value on its way into the database."""
        return None if value is None else SEALED + dialect.atlas_cipher.encrypt(self._dumps(value))  # type: ignore[attr-defined]

    def process_result_value(self, value: Any, dialect: Dialect) -> Any:
        """Decrypt a value on its way out (rows written before encryption are read as they are)."""
        if value is None:
            return None
        if not isinstance(value, str) or not value.startswith(SEALED):
            return self._legacy(value)
        try:
            return self._loads(dialect.atlas_cipher.decrypt(value[len(SEALED):]))  # type: ignore[attr-defined]
        except ValueError:
            return self._unreadable()

    def _legacy(self, value: Any) -> Any:
        return value


class SealedJSON(SealedText):
    cache_ok = True

    def _dumps(self, value: Any) -> str:
        return json.dumps(value, default=str)

    def _loads(self, text: str) -> Any:
        return json.loads(text)

    def _unreadable(self) -> Any:
        return {}

    def _legacy(self, value: Any) -> Any:
        return json.loads(value) if isinstance(value, str) else value


class VectorType(TypeDecorator[list[float]]):
    """pgvector `vector` on Postgres (no fixed dimension, so users can bring any embedding
    model), float32 bytes on SQLite where similarity is computed in-process."""

    impl = LargeBinary
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        """A pgvector column on Postgres, bytes on SQLite."""
        if dialect.name == "postgresql":
            from pgvector.sqlalchemy import Vector
            return dialect.type_descriptor(Vector())
        return dialect.type_descriptor(LargeBinary())

    def process_bind_param(self, value: Any, dialect: Dialect) -> Any:
        """A vector on its way into the database: a list on Postgres, packed float32 bytes on SQLite."""
        if value is None:
            return None
        if dialect.name == "postgresql":
            return list(map(float, value))
        return np.asarray(value, dtype=np.float32).tobytes()

    def process_result_value(self, value: Any, dialect: Dialect) -> Any:
        """A vector on its way out, as a list of floats."""
        if value is None:
            return None
        if isinstance(value, (bytes, bytearray, memoryview)):
            return np.frombuffer(bytes(value), dtype=np.float32).tolist()
        return [float(x) for x in value]
