"""The planner's needs: outcomes first, each with the tool that produces it or "none". These check how the planner
reads them, with a scripted model and a stand-in router; the prompt itself is measured by evals/planning."""
from typing import Any, cast

import pytest

from atlas.domain.models import Binding, Principal, Risk, ToolCard, ToolSet
from atlas.domain.policy import PolicyEngine
from atlas.infra.adapters.base import UserVault
from atlas.infra.llm.base import ScriptedLLM
from atlas.infra.llm.prompts import PLAN_SCHEMA, PLANNER_SYSTEM
from atlas.services.executor import RunContext
from atlas.services.planner import OutOfScope, Planner

ME = Principal(user_id="u1", context="interactive")


def tool(name: str, cap: str, risk: Risk = Risk.READ) -> ToolCard:
    return ToolCard(name=name, app=name.split("__")[0], description=cap, risk=risk, source="native", owner="system",
                    capabilities=[cap], input_schema={"type": "object", "properties": {}},
                    binding=Binding(kind="native", function=name))


FIND = tool("files__find", "find files by name")
MOVE = tool("files__move", "move or rename a file", Risk.WRITE)
LINK = tool("web__open_link", "open a web page")
MAIL = tool("mail__send", "send an email", Risk.SEND)


class Router:
    """Exact capability names only, so a test can't pass by fuzzy matching."""

    def __init__(self, menu: list[ToolCard], registry: list[ToolCard]) -> None:
        self.menu, self.registry, self.searches = menu, registry, []

    def offerable(self, card: ToolCard) -> bool:
        return True

    async def resolve_capability(self, cap: str, intent: str = "", boost: Any = None, within: Any = None) -> ToolCard | None:
        pool = [c for c in self.registry if within is None or c.name in within]
        return next((c for c in pool if cap.strip().lower() in [x.lower() for x in c.capabilities]), None)

    async def search(self, query: str, k: int = 8) -> list[ToolCard]:
        self.searches.append(query)
        return [c for c in self.registry if c not in self.menu and any(w in query.lower() for w in ("email", "send"))][:k]

    async def search_including_blocked(self, query: str, k: int = 3) -> list[ToolCard]:
        return []


def ctx(script: dict[str, Any], menu: list[ToolCard], registry: list[ToolCard]) -> tuple[RunContext, Router, ScriptedLLM]:
    router, llm = Router(menu, registry), ScriptedLLM(script)
    return RunContext(principal=ME, tools=ToolSet("u1", registry), router=cast(Any, router), policy=PolicyEngine(),
                      llm=llm, adapters={}, vault=UserVault("u1", {})), router, llm


def step(i: str, cap: str, **kw: Any) -> dict[str, Any]:
    return {"id": i, "type": "tool", "capability": cap, **kw}


def test_needs_come_first_and_are_required():
    assert list(PLAN_SCHEMA["properties"])[0] == "needs"
    assert PLAN_SCHEMA["required"][0] == "needs"
    assert "missing" not in PLAN_SCHEMA["properties"]               # one place to say "can't"


@pytest.mark.parametrize("must", ["part of the way", "one more turn", "out_of_scope", "'judgment'", "'returns'",
                                  "'goal'", "'deps'", "at the same time", "<conversation>"])
def test_the_prompt_keeps_each_rule(must):
    assert must in PLANNER_SYSTEM


def test_prompts_say_values_come_from_facts_not_guesses():
    from atlas.infra.llm.prompts import JUDGMENT_SYSTEM, REPAIR_SYSTEM
    assert "Where a value comes from" in PLANNER_SYSTEM and "read-only step" in PLANNER_SYSTEM
    assert "do not retry with another guess" in REPAIR_SYSTEM and "ask_user" in REPAIR_SYSTEM
    assert "however works best" not in REPAIR_SYSTEM
    assert "assumed" in JUDGMENT_SYSTEM


@pytest.mark.parametrize("gone", ["approval", "contingenc", "found first", "12 nodes"])
def test_the_prompt_leaves_safety_and_failures_to_the_run(gone):
    assert gone not in PLANNER_SYSTEM.lower().replace("approvals and failures are handled", "")
    assert "approval" not in PLAN_SCHEMA["properties"]["nodes"]["items"]["properties"]["type"]["enum"]


async def test_an_outcome_with_no_tool_is_a_gap_and_the_rest_is_put_to_the_user():
    plan = {"needs": [{"outcome": "the invoice found", "tool": "find files by name"},
                      {"outcome": "Sam has the invoice by email", "tool": "none"}],
            "goal": "g", "nodes": [step("n1", "find files by name")]}
    c, router, _ = ctx({"plan": [plan, plan]}, [FIND, LINK], [FIND, LINK])
    out = await Planner().plan(c, "find my invoice and email it to sam", loaded=[FIND.name, LINK.name])
    assert out.unsupported == [{"need": "Sam has the invoice by email", "why": ""}]
    assert out.nodes[0].type.value == "approval" and "Sam has the invoice by email" in out.nodes[0].intent
    assert router.searches == ["Sam has the invoice by email"]      # it looked further once, with the outcome


async def test_a_none_beside_a_bent_tool_is_trusted_not_explained_away():
    """The mailto cheat, admitted: the model plans an open-link step and also says nothing sends email."""
    plan = {"needs": [{"outcome": "Sam has the invoice by email", "tool": "none"}], "goal": "g",
            "nodes": [step("n1", "open a web page", args={"url": "mailto:sam@example.com"})]}
    c, _, _ = ctx({"plan": [plan, plan]}, [LINK], [LINK])
    out = await Planner().plan(c, "email the invoice to sam", loaded=[LINK.name])
    assert out.unsupported and out.nodes[0].type.value == "approval"   # nothing runs before the user says so


async def test_a_none_found_by_the_second_look_is_used():
    first = {"needs": [{"outcome": "Sam has the invoice by email", "tool": "none"}], "goal": "g", "nodes": []}
    second = {"needs": [{"outcome": "Sam has the invoice by email", "tool": "send an email"}], "goal": "g",
              "nodes": [{"id": "ok", "type": "approval"}, step("n1", "send an email", deps=["ok"])]}
    c, _, llm = ctx({"plan": [first, second]}, [FIND], [FIND, MAIL])
    out = await Planner().plan(c, "email sam", loaded=[FIND.name])
    assert [n.tool for n in out.nodes if n.tool] == ["mail__send"] and not out.unsupported
    assert out.discovery["added"] == ["mail__send"] and "send an email" in llm.log[1]["user"]


async def test_an_outcome_whose_tool_no_step_uses_goes_back_for_a_fix():
    forgot = {"needs": [{"outcome": "the invoice in archive", "tool": "move or rename a file"}], "goal": "g",
              "nodes": [step("n1", "find files by name")]}
    fixed = {"needs": forgot["needs"], "goal": "g",
             "nodes": [step("n1", "find files by name"), step("n2", "move or rename a file", deps=["n1"])]}
    c, _, llm = ctx({"plan": [forgot, fixed]}, [FIND, MOVE], [FIND, MOVE])
    out = await Planner().plan(c, "move my invoice to archive", loaded=[FIND.name, MOVE.name])
    assert [n.tool for n in out.nodes] == ["files__find", "files__move"]
    assert "no step uses it" in llm.log[1]["user"]


async def test_helper_steps_are_allowed():
    plan = {"needs": [{"outcome": "the invoice in archive", "tool": "move or rename a file"}], "goal": "g",
            "nodes": [step("n1", "find files by name"), step("n2", "move or rename a file", deps=["n1"])]}
    c, _, llm = ctx({"plan": plan}, [FIND, MOVE], [FIND, MOVE])
    out = await Planner().plan(c, "move my invoice to archive", loaded=[FIND.name, MOVE.name])
    assert len(out.nodes) == 2 and not out.unsupported and len(llm.log) == 1


async def test_a_tool_named_by_its_full_name_counts():
    plan = {"needs": [{"outcome": "my files listed", "tool": "files__find"}], "goal": "g",
            "nodes": [step("n1", "find files by name")]}
    c, _, llm = ctx({"plan": plan}, [FIND], [FIND])
    assert not (await Planner().plan(c, "find files", loaded=[FIND.name])).unsupported and len(llm.log) == 1


async def test_a_judgment_outcome_needs_a_judgment_step():
    plan = {"needs": [{"outcome": "which file is newest", "tool": "judgment"}], "goal": "g",
            "nodes": [step("n1", "find files by name"), {"id": "n2", "type": "judgment", "deps": ["n1"]}]}
    c, _, llm = ctx({"plan": plan}, [FIND], [FIND])
    assert len((await Planner().plan(c, "which is newest", loaded=[FIND.name])).nodes) == 2 and len(llm.log) == 1


FETCH = tool("fetch__fetch", "fetch a web page")
# the run that asked for permission it didn't need: "summary" marked none, while a reasoning step summarizes
CONTRADICTS = {"needs": [{"outcome": "the page fetched", "tool": "fetch a web page"},
                         {"outcome": "short summary of the page", "tool": "none"}], "goal": "g",
               "nodes": [step("fetch_page", "fetch a web page"),
                         {"id": "summarize", "type": "judgment", "deps": ["fetch_page"], "returns": ["summary:string"]}]}
SETTLED = {**CONTRADICTS, "needs": [CONTRADICTS["needs"][0], {"outcome": "short summary of the page", "tool": "judgment"}]}


def test_the_prompt_says_reasoning_over_results_is_judgment_and_none_means_outside():
    from atlas.infra.llm.prompts import JUDGMENT_SYSTEM
    assert "summarize, compare, choose" in PLANNER_SYSTEM and "reaching or changing something outside" in PLANNER_SYSTEM
    assert "1,500 characters" in JUDGMENT_SYSTEM


async def test_none_beside_a_reasoning_step_is_asked_about_once_and_settled():
    c, _, llm = ctx({"plan": [CONTRADICTS, SETTLED]}, [FETCH], [FETCH])
    out = await Planner().plan(c, "what does example.com say? keep it short", loaded=[FETCH.name])
    assert not out.unsupported and out.nodes[0].id == "fetch_page"            # no "go ahead with just that?"
    assert len(llm.log) == 2 and "is a 'judgment' step" in llm.log[1]["user"]
    assert {n["outcome"]: n["tool"] for n in out.needs}["short summary of the page"] == "judgment"


async def test_a_none_kept_after_asking_is_trusted():
    """It may really need something outside (a printed copy): the model said so twice, so the user is asked."""
    c, _, llm = ctx({"plan": [CONTRADICTS, CONTRADICTS]}, [FETCH], [FETCH])
    out = await Planner().plan(c, "fetch example.com and print a short summary", loaded=[FETCH.name])
    assert out.unsupported and out.nodes[0].type.value == "approval" and len(llm.log) == 2


async def test_never_possible_gets_one_more_look_then_says_so_plainly():
    never = {"needs": [{"outcome": "rent paid", "tool": "none"}], "goal": "g", "nodes": [], "out_of_scope": "it moves money"}
    c, router, llm = ctx({"plan": never}, [FIND], [FIND, MAIL])
    with pytest.raises(OutOfScope) as e:
        await Planner().plan(c, "pay my rent and email sam", loaded=[FIND.name])
    assert e.value.reply() == "I can't do this: it moves money." and not e.value.gaps
    assert router.searches and len(llm.log) == 2                   # one more turn, with a bigger menu


async def test_a_mistaken_never_is_caught_by_the_second_look():
    """qwen3:4b said no software could tell the time; with the bigger menu it planned it."""
    clock = tool("system__info", "check the time")
    wrong = {"needs": [{"outcome": "the time", "tool": "none"}], "goal": "g", "nodes": [], "out_of_scope": "can't tell time"}
    right = {"needs": [{"outcome": "the time", "tool": "check the time"}], "goal": "g", "nodes": [step("n1", "check the time")]}
    c, _, _ = ctx({"plan": [wrong, right]}, [FIND], [FIND, clock])
    c.router.search = lambda q, k=8: _found([clock])                    # type: ignore[method-assign]
    out = await Planner().plan(c, "what time is it?", loaded=[FIND.name])
    assert [n.tool for n in out.nodes] == ["system__info"]


async def _found(cards: list[ToolCard]) -> list[ToolCard]:
    return cards


async def test_a_whole_menu_line_counts_as_any_of_its_names():
    line = "move or rename a file | rename a file"
    plan = {"needs": [{"outcome": "renamed", "tool": line}], "goal": "g", "nodes": [step("n1", line)]}
    c, _, llm = ctx({"plan": plan}, [MOVE], [MOVE])
    out = await Planner().plan(c, "rename it", loaded=[MOVE.name])
    assert [n.tool for n in out.nodes] == ["files__move"] and len(llm.log) == 1


async def test_a_fallback_without_its_trigger_is_dropped_not_fatal():
    plan = {"needs": [], "goal": "g", "nodes": [step("n1", "find files by name",
                                                     contingencies=[{"condition": "no files"}, {"on": "no_result"}])]}
    c, _, _ = ctx({"plan": plan}, [FIND], [FIND])
    out = await Planner().plan(c, "find", loaded=[FIND.name])
    assert [x.on for x in out.nodes[0].contingencies] == ["no_result"]


async def test_a_plan_without_needs_still_works():
    """Hosted models without a schema grammar may leave optional-looking things out; that isn't fatal."""
    c, _, _ = ctx({"plan": {"needs": [], "goal": "g", "nodes": [step("n1", "find files by name")]}}, [FIND], [FIND])
    assert len((await Planner().plan(c, "find", loaded=[FIND.name])).nodes) == 1


async def test_none_written_as_the_outcome_itself_is_filler_not_a_gap():
    """A real qwen3:8b plan for 'open the file 109' listed {outcome: 'none', tool: 'none'}: no search for that."""
    plan = {"needs": [{"outcome": "the file is open", "tool": "find files by name"}, {"outcome": "none", "tool": "none"}],
            "goal": "g", "nodes": [step("n1", "find files by name")]}
    c, router, llm = ctx({"plan": plan}, [FIND], [FIND])
    out = await Planner().plan(c, "open the file 109", loaded=[FIND.name])
    assert not out.unsupported and router.searches == [] and len(llm.log) == 1


@pytest.mark.parametrize("filler", ["none", "None.", "n/a", ""])
async def test_out_of_scope_written_as_none_is_not_a_refusal(filler):
    """qwen3:8b wrote out_of_scope: "none" beside a correct plan, and it became "partly done"."""
    plan = {"needs": [{"outcome": "files listed", "tool": "find files by name"}], "goal": "g",
            "nodes": [step("n1", "find files by name")], "out_of_scope": filler}
    c, router, llm = ctx({"plan": plan}, [FIND], [FIND])
    out = await Planner().plan(c, "list my files", loaded=[FIND.name])
    assert not out.unsupported and router.searches == [] and len(llm.log) == 1


@pytest.mark.parametrize("filler", ["none", "None", "null", "n/a", ""])
async def test_a_filler_foreach_means_no_loop(filler):
    """qwen3:8b wrote foreach: "none" on "open the patent drafts", and the old code crashed before doing anything."""
    plan = {"needs": [{"outcome": "files found", "tool": "find files by name"}], "goal": "g",
            "nodes": [step("n1", "find files by name", foreach=filler)]}
    c, _, llm = ctx({"plan": plan}, [FIND], [FIND])
    out = await Planner().plan(c, "find my drafts", loaded=[FIND.name])
    assert out.nodes[0].foreach is None and len(llm.log) == 1          # no fix-up turn spent on it


def test_the_menu_holds_25_tools_and_an_expansion_is_not_cut_off():
    from atlas.core.config import Settings
    from atlas.domain.models import Binding, ToolCard
    from atlas.services.planner import EXPAND_MAX
    assert Settings().tool_budget == 25
    cards = [ToolCard(name=f"app__t{i}", app="app", description="does a thing", capabilities=[f"do thing {i}"],
                      binding=Binding(kind="native")) for i in range(25 + EXPAND_MAX)]
    assert len(Planner(menu_size=25).menu(cards)) == 25 + EXPAND_MAX     # the 25 it started with, and what was added
