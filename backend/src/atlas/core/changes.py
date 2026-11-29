"""In-process "this changed" signals, keyed by name (a run id), for the live update streams.

A waiter wakes as soon as something in this process notifies its key; its timeout also catches changes
made elsewhere (cloud workers save runs in their own processes), at the cost of a short delay.
"""
from __future__ import annotations

import asyncio


class Changes:
    def __init__(self) -> None:
        self._waiting: dict[str, set[asyncio.Event]] = {}

    def notify(self, key: str) -> None:
        """Wake everyone waiting on this key (a run changed: its live stream sends the update)."""
        for event in self._waiting.get(key, ()):
            event.set()

    async def wait(self, key: str, within: float) -> bool:
        """True if notified within `within` seconds, else False."""
        event = asyncio.Event()
        self._waiting.setdefault(key, set()).add(event)
        try:
            await asyncio.wait_for(event.wait(), within)
            return True
        except TimeoutError:
            return False
        finally:
            waiters = self._waiting.get(key)
            if waiters is not None:
                waiters.discard(event)
                if not waiters:
                    del self._waiting[key]
