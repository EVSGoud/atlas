"""Questions a running step is waiting on right now (see atlas.domain.elicitation for how a question is read,
checked and answered)."""
from __future__ import annotations

import asyncio
from typing import Any

from atlas.domain.elicitation import MAX_FIELDS, MAX_PER_STEP, SENSITIVE, answer_for, as_question, question_id, read_request

__all__ = ["MAX_FIELDS", "MAX_PER_STEP", "SENSITIVE", "LiveQuestions", "answer_for", "as_question", "question_id",
           "read_request"]


class LiveQuestions:
    """Questions a running step is waiting on right now, by run: an answer sent while the call is still open goes
    straight to it, without the run having to pause and start the step again. In-process only: a run working in
    another process (cloud workers) pauses instead (Executor.elicit_wait_s = 0)."""

    def __init__(self) -> None:
        self._open: dict[str, tuple[str, dict[str, Any], asyncio.Future[dict[str, Any]]]] = {}

    def open(self, run_id: str, user_id: str, q: dict[str, Any]) -> asyncio.Future[dict[str, Any]]:
        """Hold a tool's question open for this run; the future gets the person's answer."""
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._open[run_id] = (user_id, q, fut)
        return fut

    def close(self, run_id: str) -> None:
        """Stop holding the run's question (answered, or the wait is over)."""
        self._open.pop(run_id, None)

    def question(self, run_id: str, user_id: str) -> dict[str, Any] | None:
        """The question this run is waiting on right now, if this person may answer it."""
        got = self._open.get(run_id)
        return got[1] if got and got[0] == user_id and not got[2].done() else None

    def deliver(self, run_id: str, user_id: str, answer: dict[str, Any]) -> bool:
        """Hand an answer to the waiting tool. False if nothing is waiting, it's someone else's, or it was answered already."""
        got = self._open.get(run_id)
        if not got or got[0] != user_id or got[2].done():
            return False
        got[2].set_result(answer)
        return True
