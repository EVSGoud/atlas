"""A tool that raises is a failed call the rethink can read, never the end of the run."""
from typing import Any

import pytest

from atlas.domain.models import Binding, Principal, Risk, ToolCard
from atlas.infra.adapters.base import CallContext, NotConnected, UserVault
from atlas.infra.adapters.native import NativeAdapter, NativeRegistry, ToolError

CTX = CallContext(principal=Principal(user_id="u1"), vault=UserVault("u1", {}))


async def run(raiser: Any):
    reg = NativeRegistry()

    async def fn() -> None:
        raise raiser
    reg.functions["t__x"] = fn
    card = ToolCard(name="t__x", app="t", description="d", risk=Risk.READ, source="native", owner="system",
                    binding=Binding(kind="native"))
    return await NativeAdapter(reg).call(card, {}, CTX)


@pytest.mark.parametrize("raised,status,words", [
    (FileNotFoundError(2, "No such file or directory", "C:/x/y"), 404, "not found: C:/x/y"),
    (PermissionError(13, "Permission denied", "C:/x"), 403, "not allowed: C:/x"),
    (IsADirectoryError(21, "Is a directory"), 500, "IsADirectoryError"),
    (ValueError("boom"), 500, "ValueError: boom"),
    (ToolError("its own words", 409), 409, "its own words"),
])
async def test_a_tool_that_raises_gives_a_failed_call_with_what_went_wrong(raised, status, words):
    res = await run(raised)
    assert not res.ok and res.status == status and words in str(res.error)


async def test_not_connected_still_reaches_the_run_so_it_can_ask_the_user_to_sign_in():
    with pytest.raises(NotConnected):
        await run(NotConnected("web", "http://connect", "", ""))
