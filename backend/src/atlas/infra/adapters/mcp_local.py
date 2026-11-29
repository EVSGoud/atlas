"""MCP servers that are programs on this computer, spoken to over stdio (the MCP SDK's stdio client).

Each is started the first time it's needed and kept running, so a server that holds state (an open browser, a
database connection) keeps it between calls, and later calls skip the start-up. It stops after IDLE_S without use,
when Atlas shuts down, or when the server is changed or removed. If it crashes, the call that saw it says why (from
the last lines it wrote to its log), and the next call starts it again.

One task owns each running program: it opens the connection and is the only one that closes it, because the SDK's
connection must be closed by the task that opened it. Calls borrow the open session from any task.

The program gets only a minimal environment (the SDK's default: PATH and the like, nothing of Atlas's own), plus
the variables the person gave for it. Its error output goes to a log file per server.
"""
from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

IDLE_S = 15 * 60
START_TIMEOUT_S = 120                  # a first start may download the package (npx, uvx)
STOP_TIMEOUT_S = 10
LOG_TAIL = 400
# no shell runs the command, but Windows passes a .cmd launcher (npx.cmd) through cmd.exe, which reads these
UNSAFE = re.compile(r'[&|<>^"\r\n\x00]')


class LocalServerFailed(Exception):
    """Said in words: the program couldn't start, or stopped."""


def check_command(command: list[str], env: dict[str, str] | None = None) -> None:
    """Refuse a command or environment Atlas won't run: empty, or with shell characters (& | < > ^ " and line breaks)."""
    if not command or not command[0].strip():
        raise ValueError("give the program to run, e.g. [\"uvx\", \"mcp-server-fetch\"]")
    for part in command:
        if UNSAFE.search(part):
            raise ValueError(f"{part!r} has a character that isn't allowed in a command (& | < > ^ \" or a line break)")
    for k, v in (env or {}).items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", k) or UNSAFE.search(v):
            raise ValueError(f"{k!r} isn't a usable environment variable")


def _answered(e: BaseException) -> bool:
    """The program itself answered with an error (it's still running), as opposed to the connection breaking."""
    from mcp.shared.exceptions import MCPError
    return isinstance(e, MCPError) and e.code != CONNECTION_CLOSED


CONNECTION_CLOSED = -32000


class _Running:
    def __init__(self, key: tuple[Any, ...]) -> None:
        self.key = key                                   # what was started: a change means a restart
        self.session: Any = None
        self.ready, self.stop, self.done = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.error: BaseException | None = None
        self.busy, self.last_used = 0, time.monotonic()
        self.askers: list[Any] = []                      # the calls in flight that can take a question
        self.task: asyncio.Task[None] | None = None


class LocalServers:
    def __init__(self, log_dir: Path) -> None:
        self.log_dir = log_dir
        self._running: dict[str, _Running] = {}
        self._lock = asyncio.Lock()

    def log_path(self, server_id: str) -> Path:
        """Where a program's output is logged."""
        return self.log_dir / f"{server_id}.log"

    @contextlib.asynccontextmanager
    async def session(self, server_id: str, command: list[str], env: dict[str, str] | None = None,
                      ask: Any = None) -> AsyncIterator[Any]:
        """An open session to the program, started if it isn't running. `ask` takes the program's questions to the
        person (MCP elicitation) while this call is the only one in flight (see _question)."""
        r = await self._ensure(server_id, command, env or {})
        r.busy += 1
        if ask is not None:
            r.askers.append(ask)
        try:
            yield r.session
        except Exception as e:
            if not _answered(e):
                # the connection broke (the program exited or stopped answering): the next call starts it again
                r.error = r.error or e
                r.stop.set()
                raise LocalServerFailed(self._why(server_id, r)) from None
            raise
        finally:
            r.busy -= 1
            r.last_used = time.monotonic()
            if ask is not None:
                r.askers.remove(ask)

    def _question(self, server_id: str) -> Any:
        """The one elicitation callback of a program's long-lived session. A question doesn't say which call it's for,
        so it goes to the call that asked only while that call is the only one in flight; with several, Atlas can't
        tell whose question it is and declines it rather than guess."""
        async def on_question(context: Any, params: Any) -> Any:
            from mcp import types
            r = self._running.get(server_id)
            if r is None or r.busy != 1 or len(r.askers) != 1:
                return types.ElicitResult(action="decline")
            return await r.askers[0](context, params)
        return on_question

    async def _ensure(self, server_id: str, command: list[str], env: dict[str, str]) -> _Running:
        key = (tuple(command), tuple(sorted(env.items())))
        async with self._lock:
            r = self._running.get(server_id)
            if r is not None and (r.done.is_set() or r.key != key):
                await self._stop(r)
                r = None
            if r is None:
                r = _Running(key)
                r.task = asyncio.create_task(self._own(server_id, r, command, env), name=f"mcp-local-{server_id}")
                self._running[server_id] = r
        try:
            await asyncio.wait_for(r.ready.wait(), START_TIMEOUT_S)
        except TimeoutError:
            r.stop.set()
            raise LocalServerFailed(f"the program didn't start within {START_TIMEOUT_S} s") from None
        if r.session is None:
            raise LocalServerFailed(self._why(server_id, r))
        return r

    async def _own(self, server_id: str, r: _Running, command: list[str], env: dict[str, str]) -> None:
        from mcp import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client
        self.log_dir.mkdir(parents=True, exist_ok=True)
        try:
            opened = await asyncio.to_thread(open, self.log_path(server_id), "a", encoding="utf-8", errors="replace")
            with opened as log:
                log.write(f"\n--- started {time.strftime('%Y-%m-%d %H:%M:%S')}: {' '.join(command)}\n")
                log.flush()
                params = StdioServerParameters(command=command[0], args=command[1:], env=env or None)
                async with stdio_client(params, errlog=log) as (read, write):
                    async with ClientSession(read, write, elicitation_callback=self._question(server_id)) as session:
                        await session.initialize()
                        r.session = session
                        r.ready.set()
                        while not r.stop.is_set():
                            idle = r.last_used + IDLE_S - time.monotonic()
                            if idle <= 0 and r.busy == 0:
                                break
                            with contextlib.suppress(TimeoutError):
                                await asyncio.wait_for(r.stop.wait(), max(idle, 5))
        except Exception as e:  # couldn't start, or stopped: recorded for the call that's waiting
            r.error = e
        finally:
            r.session = None
            r.ready.set()
            r.done.set()

    def _why(self, server_id: str, r: _Running) -> str:
        e = r.error
        while e is not None and getattr(e, "exceptions", None):
            e = e.exceptions[0]                                            # type: ignore[attr-defined]
        if isinstance(e, FileNotFoundError):
            said = "the program wasn't found: is it installed, and on PATH?"
        elif e is not None:
            said = f"the program stopped: {type(e).__name__}: {e}"[:200]
        else:
            said = "the program stopped"
        tail = self.tail(server_id)
        return f"{said}{f' (its last words: {tail})' if tail else ''}"

    def tail(self, server_id: str) -> str:
        """The end of a program's log, to explain why it stopped."""
        try:
            text = self.log_path(server_id).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        last = text.rsplit("\n--- started ", 1)[-1].split("\n", 1)[-1]   # this run's lines only
        return " ".join(last.split())[-LOG_TAIL:]

    async def _stop(self, r: _Running) -> None:
        r.stop.set()
        if r.task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(r.task), STOP_TIMEOUT_S)
            except (TimeoutError, Exception):
                r.task.cancel()

    async def stop(self, server_id: str) -> None:
        """Stop a program if it's running."""
        async with self._lock:
            r = self._running.pop(server_id, None)
            if r is not None:
                await self._stop(r)

    def running(self) -> list[str]:
        """The servers whose programs are running now."""
        return [k for k, r in self._running.items() if r.session is not None and not r.done.is_set()]

    async def close(self) -> None:
        """Stop every program Atlas started (when Atlas stops)."""
        for server_id in list(self._running):
            await self.stop(server_id)
