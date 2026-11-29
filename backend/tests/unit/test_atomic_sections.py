"""The two places where the executor's safety rests on "check, then act, with nothing awaited in between".

Everything runs on one thread, so a stretch of code with no `await` can't be interleaved with anything. One future
`await` inside either stretch would reopen the race with no test noticing, so this fails when one appears.
"""
import inspect

from atlas.services.executor import Executor


def between(source: str, start: str, end: str) -> str:
    a = source.index(start)
    return source[a:source.index(end, a)]


def test_the_claim_is_not_a_coroutine():
    assert not inspect.iscoroutinefunction(Executor._claim)


def test_nothing_is_awaited_between_claiming_a_step_and_starting_its_call():
    src = inspect.getsource(Executor._call)
    stretch = between(src, "self._claim(", "res = await")                    # the call itself is the first wait
    assert "await" not in stretch


def test_nothing_is_awaited_between_the_last_check_of_an_edit_and_the_plan_being_swapped():
    src = inspect.getsource(Executor._apply)
    stretch = between(src, "started = sorted(", "run.plan = trial")
    assert "await" not in stretch
