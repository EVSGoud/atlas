"""Live updates as server-sent events: the web app follows runs and the library job without polling."""
from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from fastapi import Request
from fastapi.responses import StreamingResponse

STREAM_S = 300          # each stream ends after this; the client reconnects (re-checking its sign-in)


def event_stream(request: Request, read: Callable[[], Awaitable[Any]], wait: Callable[[], Awaitable[Any]],
                 finished: Callable[[Any], bool]) -> StreamingResponse:
    """Sends `read()` whenever it changes (after each `wait()`), until `finished` or STREAM_S."""
    async def events() -> AsyncIterator[str]:
        last, deadline, quiet = "", time.monotonic() + STREAM_S, 0
        while time.monotonic() < deadline and not await request.is_disconnected():
            data = await read()
            body = json.dumps(data, separators=(",", ":"), default=str)
            if body != last:
                last, quiet = body, 0
                yield f"data: {body}\n\n"
            elif (quiet := quiet + 1) % 8 == 0:
                yield ": still here\n\n"           # keeps proxies from closing an idle stream
            if finished(data):
                return
            await wait()

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"cache-control": "no-store", "x-accel-buffering": "no"})
