"""Structured logging with a per-request id. Secrets are redacted before anything is written."""
from __future__ import annotations

import contextvars
import json
import logging
import sys
import time

from atlas.core.redact import redact

request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


class _Formatter(logging.Formatter):
    def __init__(self, as_json: bool) -> None:
        super().__init__()
        self.as_json = as_json

    def format(self, record: logging.LogRecord) -> str:
        """One log line, secrets redacted: plain text, or JSON with the request id and any extra data."""
        msg = redact(record.getMessage())
        if self.as_json:
            payload = {"ts": round(time.time(), 3), "level": record.levelname, "logger": record.name,
                       "request_id": request_id.get(), "msg": msg}
            extra = getattr(record, "data", None)
            if extra:
                payload["data"] = json.loads(redact(json.dumps(extra, default=str)))
            return json.dumps(payload)
        return f"{record.levelname:<7} {record.name} [{request_id.get()}] {msg}"


def setup_logging(level: str = "INFO", as_json: bool = False) -> None:
    """Send logs to stdout at this level, as plain text or JSON."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_Formatter(as_json))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)


def get_logger(name: str) -> logging.Logger:
    """A named logger."""
    return logging.getLogger(name)
