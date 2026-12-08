"""The reply: what code says is true whatever the model writes, and what happens when the model can't write it.

    quick reply     a run that only did what was asked (actions, not reads), with nothing to report: no model call
    the answer call a read's result is the answer, so it's written by the model (or shown as it came, if it can't)
    What I did      every call that was made and how it went, from the record code kept
    provider        a rate limit is waited out as long as the provider says, up to a minute, not 1 and 2 seconds
"""
from types import SimpleNamespace

import httpx
import pytest

from atlas.domain.models import ToolResult
from atlas.infra.llm.base import LLMError
from atlas.infra.llm.providers import ChatProvider, ModelConfig
from tests.unit.test_harness_guards import NOTE, READ, Tools, start, step

NEEDS_NOTE = [{"outcome": "the note added", "tool": NOTE.name}]
NEEDS_READ = [{"outcome": "what the file says", "tool": READ.name}]


def run_of(nodes, needs, script=None, tools=None, **kw):  # type: ignore[no-untyped-def]
    ex, ctx, llm, tools, _, run = start(nodes, script or {}, tools or Tools(), **kw)
    run.plan.needs, run.plan.goal = needs, "Add a note about Q3."
    return ex, ctx, llm, tools, run


# ---------------------------------------------------------------- quick reply
async def test_a_run_that_only_did_what_was_asked_costs_no_model_call_for_its_reply():
    ex, ctx, llm, _, run = run_of([step("n1", NOTE, args={"q": "Q3"})], NEEDS_NOTE)
    run = await ex.advance(run, ctx)
    assert run.status == "done" and llm.log == [] and run.reply.startswith("Done: Add a note about Q3.")
    assert "What I did" not in run.reply


async def test_a_read_is_written_by_the_model_because_its_result_is_the_answer():
    ex, ctx, llm, _, run = run_of([step("n1", READ, args={"q": "Q3"})], NEEDS_READ,
                                  {"answer": {"reply": "Revenue was 42."}})
    run = await ex.advance(run, ctx)
    assert [e["purpose"] for e in llm.log] == ["answer"] and run.reply.startswith("Revenue was 42.")


async def test_anything_to_report_goes_to_the_model_even_for_an_action():
    ex, ctx, llm, _, run = run_of([step("n1", NOTE, args={"q": "Q3"})], NEEDS_NOTE, {"answer": {"reply": "Noted."}})
    run.notes.append("n0: skipped, you declined it")
    run = await ex.advance(run, ctx)
    assert [e["purpose"] for e in llm.log] == ["answer"]


async def test_the_quick_reply_can_be_turned_off():
    ex, ctx, llm, _, run = run_of([step("n1", NOTE, args={"q": "Q3"})], NEEDS_NOTE, {"answer": {"reply": "Noted."}})
    ex.quick_reply = False
    run = await ex.advance(run, ctx)
    assert [e["purpose"] for e in llm.log] == ["answer"] and run.reply.startswith("Noted.")


# ---------------------------------------------------------------- when the model can't write it
async def test_when_the_answer_call_fails_the_results_are_shown_as_they_came_and_redacted():
    secret = "sk-" + "a" * 40
    result = ToolResult(ok=True, status=200, data={"text": f"The deposit is 1200 (key {secret})"})
    ex, ctx, llm, _, run = run_of([step("n1", READ, args={"q": "lease"})], NEEDS_READ, {}, Tools({READ.name: result}))
    run.notes.append("n0: skipped, no longer needed")
    run = await ex.advance(run, ctx)
    assert run.status == "done" and "here is what came back" in run.reply and "The deposit is 1200" in run.reply
    assert secret not in run.reply and "Notes:" in run.reply                    # and what was skipped is still said


async def test_a_long_result_is_cut_in_the_fallback():
    big = ToolResult(ok=True, status=200, data={"text": "word " * 2_000})
    ex, ctx, _, _, run = run_of([step("n1", READ, args={"q": "x"})], NEEDS_READ, {}, Tools({READ.name: big}))
    run = await ex.advance(run, ctx)
    assert len(run.reply) < 1_200 and "…" in run.reply


# ---------------------------------------------------------------- What I did
async def test_what_i_did_counts_repeats_and_failures_from_the_record():
    nodes = [step("n1", READ, args={"q": "a"}), step("n2", READ, deps=["n1"], foreach="${n1.items}",
                                                      args={"q": "${item.root}"})]
    tools = Tools({READ.name: [ToolResult(ok=True, status=200, data={"items": ["a", "b", "c"]}), OK_ITEM, OK_ITEM,
                               ToolResult(ok=False, status=404, error="no")]})
    ex, ctx, _, _, run = run_of(nodes, [], {"repair": {"action": "skip_with_note", "reason": "gone"},
                                           "answer": {"reply": "Two of three."}}, tools)
    run = await ex.advance(run, ctx)
    assert "What I did" not in run.reply and "Couldn't complete" not in run.reply     # a skipped item isn't a dead tool


OK_ITEM = ToolResult(ok=True, status=200, data={"text": "fine"})


async def test_a_model_that_overstates_is_still_followed_by_what_really_happened():
    ex, ctx, _, _, run = run_of([step("n1", NOTE, args={"q": "Q3"})], NEEDS_READ,
                                {"answer": {"reply": "I emailed everyone and deleted the old files."}},
                                Tools({NOTE.name: ToolResult(ok=False, status=404, error="no")}),)
    run.plan.needs = NEEDS_NOTE
    run = await ex.advance(run, ctx)
    assert "Couldn't complete: add note." in run.reply


# ---------------------------------------------------------------- the provider waits out a rate limit
def provider(handler, **kw):  # type: ignore[no-untyped-def]
    cfg = ModelConfig(provider="openai_compatible", model="m", base_url="https://x.test/v1")
    return ChatProvider(cfg, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), **kw)


def sleeps(monkeypatch):  # type: ignore[no-untyped-def]
    waited: list[float] = []

    async def fake(seconds: float) -> None:
        waited.append(round(seconds, 3))
    # only the provider's own waits: patching asyncio.sleep itself would also catch background tasks other tests left
    monkeypatch.setattr("atlas.infra.llm.providers.asyncio", SimpleNamespace(sleep=fake))
    return waited


def limited(times: int, **headers: str):  # type: ignore[no-untyped-def]
    left = [times]

    def handler(request: httpx.Request) -> httpx.Response:
        if left[0] > 0:
            left[0] -= 1
            return httpx.Response(429, headers=headers, json={"error": "slow down"})
        return httpx.Response(200, json={"ok": True})
    return handler


async def test_retry_after_is_believed(monkeypatch):
    waited = sleeps(monkeypatch)
    assert await provider(limited(1, **{"retry-after": "20"}))._post("/chat", {}) == {"ok": True}
    assert waited == [20.0]


async def test_retry_after_is_capped(monkeypatch):
    waited = sleeps(monkeypatch)
    await provider(limited(1, **{"retry-after": "600"}), max_retry_after=45.0)._post("/chat", {})
    assert waited == [45.0]


async def test_a_rate_limit_with_no_hint_backs_off_and_then_gives_up(monkeypatch):
    waited = sleeps(monkeypatch)
    with pytest.raises(LLMError) as e:
        await provider(limited(99))._post("/chat", {})
    assert waited == [2.0, 4.0, 8.0, 16.0, 32.0] and e.value.status == 429


async def test_other_errors_are_still_tried_three_times(monkeypatch):
    waited = sleeps(monkeypatch)
    with pytest.raises(LLMError):
        await provider(lambda r: httpx.Response(503, json={}))._post("/chat", {})
    assert waited == [1.0, 2.0]


# ---------------------------------------------------------------- what the person sees is in plain words
async def test_the_reply_has_no_tool_names_or_step_ids():
    ex, ctx, _, _, run = run_of([step("n1", NOTE, args={"q": "Q3"})], NEEDS_NOTE)
    run = await ex.advance(run, ctx)
    assert "Couldn't complete" not in run.reply and "What I did" not in run.reply
    assert "crm" not in run.reply and "__" not in run.reply and "n1" not in run.reply


def test_the_answer_has_a_personality_and_the_reply_has_no_tool_scorecard():
    from atlas.infra.llm.prompts import ANSWER_SYSTEM
    assert "warm" in ANSWER_SYSTEM and "personality" in ANSWER_SYSTEM


def test_the_answer_prompt_reads_results_for_meaning_and_hides_the_workings():
    from atlas.infra.llm.prompts import ANSWER_SYSTEM
    assert "already existed" in ANSWER_SYSTEM and "created=false" in ANSWER_SYSTEM and "tool names" in ANSWER_SYSTEM
