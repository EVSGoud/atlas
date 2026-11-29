"""A tool's question to the person (MCP elicitation): what Atlas will show, what it refuses, and how answers are read."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from atlas.domain.models import ToolResult
from atlas.services.elicit import MAX_FIELDS, LiveQuestions, answer_for, as_question, question_id, read_request
from atlas.services.executor import Executor


def form(message="How many people?", **props):  # type: ignore[no-untyped-def]
    required = [k for k, v in props.items() if v.pop("required", True)]
    return {"mode": "form", "message": message, "requested_schema": {"type": "object", "properties": props,
                                                                      "required": required}}


PEOPLE = form(people={"type": "integer", "title": "People"})


# ---------------------------------------------------------------- what's shown
def test_a_form_is_read_into_fields():
    q = read_request(form(people={"type": "integer", "title": "People", "description": "including you"},
                          when={"type": "string", "enum": ["lunch", "dinner"], "required": False}), "bookings")
    assert q["mode"] == "form" and q["server"] == "bookings" and "refused" not in q
    assert [(f["name"], f["type"], f["options"], f["required"]) for f in q["fields"]] == [
        ("people", "integer", [], True), ("when", "string", ["lunch", "dinner"], False)]


def test_the_servers_words_are_cleaned_and_kept_short():
    q = read_request(form(message="Pick one\x1b[31m‮" + "x" * 900, a={"type": "string"}), "s")
    assert "\x1b" not in q["message"] and "‮" not in q["message"] and len(q["message"]) <= 502   # 500 + " …"


def test_a_question_without_words_still_says_who_asks():
    assert read_request(form(message="", a={"type": "string"}), "bookings")["message"] == "bookings has a question"


@pytest.mark.parametrize("props, message", [
    ({"password": {"type": "string"}}, "Log in"),
    ({"code": {"type": "string", "title": "Your PIN"}}, "Confirm"),
    ({"key": {"type": "string", "description": "your API key"}}, "Connect"),
    ({"number": {"type": "string"}}, "Enter your credit card details"),
    ({"words": {"type": "string"}}, "Type your wallet seed phrase"),
    ({"otp": {"type": "string"}}, "Enter the one-time code we sent"),
])
def test_a_form_asking_for_a_secret_is_refused(props, message):
    assert "password, key or card" in read_request(form(message, **props), "s")["refused"]


def test_a_harmless_form_isnt_mistaken_for_a_secret():
    q = read_request(form("Which keyboard layout and spin class?", layout={"type": "string"}), "s")
    assert "refused" not in q


def test_a_form_that_is_too_big_or_not_flat_is_refused():
    big = form(**{f"f{i}": {"type": "string"} for i in range(MAX_FIELDS + 1)})
    assert "more than" in read_request(big, "s")["refused"]
    nested = form(address={"type": "object"})
    assert "simple values" in read_request(nested, "s")["refused"]


@pytest.mark.parametrize("url, ok", [("https://pay.example.com/setup?x=1", True), ("http://pay.example.com", False),
                                     ("javascript:alert(1)", False), ("https:///nohost", False)])
def test_a_link_to_open_must_be_https(url, ok):
    q = read_request({"mode": "url", "message": "Finish setup", "url": url, "elicitation_id": "e1"}, "s")
    assert ("refused" not in q) is ok
    if ok:
        assert q["host"] == "pay.example.com"


def test_the_question_reads_as_the_servers_and_warns_when_a_rerun_may_repeat_work():
    q = read_request(PEOPLE, "bookings")
    assert as_question(q, "bookings", repeats=False) == "bookings asks: How many people?"
    assert "may repeat anything it did" in as_question(q, "bookings", repeats=True)


# ---------------------------------------------------------------- answers
def test_a_one_field_form_takes_an_answer_in_words():
    assert answer_for(read_request(PEOPLE, "s"), "4") == {"action": "accept", "content": {"people": 4}}


@pytest.mark.parametrize("text, problem", [("four", "give a number"), ("4.5", "whole number"), ("", "is needed")])
def test_an_answer_that_doesnt_fit_says_why(text, problem):
    with pytest.raises(ValueError, match=problem):
        answer_for(read_request(PEOPLE, "s"), text)


def test_choices_booleans_and_numbers_are_read_as_their_types():
    q = read_request(form(when={"type": "string", "enum": ["Lunch", "Dinner"]}, outside={"type": "boolean"},
                          budget={"type": "number", "required": False}), "s")
    got = answer_for(q, fields={"when": "dinner", "outside": "yes", "budget": "42.5"})
    assert got == {"action": "accept", "content": {"when": "Dinner", "outside": True, "budget": 42.5}}
    with pytest.raises(ValueError, match="pick one of Lunch, Dinner"):
        answer_for(q, fields={"when": "brunch", "outside": "no"})
    with pytest.raises(ValueError, match="yes or no"):
        answer_for(q, fields={"when": "Lunch", "outside": "maybe"})


def test_a_field_the_form_doesnt_have_is_refused():
    with pytest.raises(ValueError, match="no colour"):
        answer_for(read_request(PEOPLE, "s"), fields={"people": "2", "colour": "red"})


def test_no_thanks_a_link_and_a_refused_question():
    assert answer_for(read_request(PEOPLE, "s"), decline=True) == {"action": "decline"}
    link = read_request({"mode": "url", "message": "m", "url": "https://x.example/a"}, "s")
    assert answer_for(link, "done") == {"action": "accept"}
    secret = read_request(form("Log in", password={"type": "string"}), "s")
    assert answer_for(secret, "hunter2") == {"action": "decline"}          # never passed on, even if typed


def test_the_same_question_asked_again_is_recognised():
    a, b = read_request(PEOPLE, "s"), read_request(PEOPLE, "s")
    assert question_id("t", a) == question_id("t", b)
    assert question_id("t", a) != question_id("other", a)
    assert question_id("t", a) != question_id("t", read_request(form("How many guests?", people={"type": "integer"}), "s"))


# ---------------------------------------------------------------- live answers
async def test_a_live_answer_reaches_only_its_own_run_and_person_once():
    live = LiveQuestions()
    fut = live.open("r1", "u1", {"q": 1})
    assert live.question("r1", "u2") is None and not live.deliver("r1", "u2", {"action": "accept"})
    assert not live.deliver("r2", "u1", {"action": "accept"})
    assert live.deliver("r1", "u1", {"action": "accept"}) and await fut == {"action": "accept"}
    assert not live.deliver("r1", "u1", {"action": "decline"})          # already answered
    live.close("r1")
    assert live.question("r1", "u1") is None


async def test_waiting_on_the_person_doesnt_count_against_a_tools_time_limit():
    run = NS(asking=0, waiting_s=0.0)

    async def slow_call() -> ToolResult:
        run.asking = 1                                  # the tool asks, and the person takes a while
        await asyncio.sleep(0.4)
        run.asking, run.waiting_s = 0, 0.4
        await asyncio.sleep(0.05)
        return ToolResult(ok=True, data="booked", status=200)
    assert (await Executor._timed(run, slow_call(), 0.2)).data == "booked"      # 0.45 s, but only 0.05 s of work


async def test_a_tool_that_is_just_slow_still_times_out():
    run = NS(asking=0, waiting_s=0.0)
    with pytest.raises(TimeoutError):
        await Executor._timed(run, asyncio.sleep(1), 0.1)
