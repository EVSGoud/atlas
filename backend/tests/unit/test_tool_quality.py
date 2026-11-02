"""Argument checking with fix-it messages, and shaping tool output for the model."""
from atlas.domain.guardrails.output_guard import for_model, shape
from atlas.domain.tool_args import check_args

ARXIV = {"type": "object", "required": ["search_query"], "properties": {
    "search_query": {"type": "string"}, "max_results": {"type": "integer", "minimum": 1, "maximum": 1000},
    "sortBy": {"type": "string", "enum": ["relevance", "lastUpdatedDate", "submittedDate"]},
    "authors": {"type": "array", "items": {"type": "string"}}, "exact": {"type": "boolean"}}}


def test_harmless_slips_are_fixed():
    args, problems = check_args(ARXIV, {"search_query": "modality gap", "max_results": "5", "exact": "true",
                                        "authors": "Liang"})
    assert problems == [] and args == {"search_query": "modality gap", "max_results": 5, "exact": True,
                                       "authors": ["Liang"]}


def test_real_mistakes_get_fix_it_messages():
    _, problems = check_args(ARXIV, {"max_results": 0, "sortBy": "date"})
    assert "missing search_query" in problems
    assert "sortBy must be one of relevance, lastUpdatedDate, submittedDate (got 'date')" in problems
    assert "max_results must be at least 1 (got 0)" in problems
    args, problems = check_args(ARXIV, {"search_query": 42})          # a number where text is expected: fixed
    assert problems == [] and args["search_query"] == "42"
    _, problems = check_args(ARXIV, {"search_query": ["a", "b"]})
    assert problems == ["search_query must be string (got list ['a', 'b'])"]


def test_untyped_parameters_accept_anything():
    _, problems = check_args({"type": "object", "properties": {"to": {}}, "required": ["to"]}, {"to": ["a@x.io"]})
    assert problems == []


def test_shaping_drops_noise_and_cuts_long_lists_with_a_hint():
    data = {"items": [{"id": i, "title": f"t{i}", "node_id": "MDQ", "_links": {"self": "…"}, "body": None}
                      for i in range(40)], "next": None}
    shaped = shape(data)
    assert len(shaped["items"]) == 26 and "15 more items not shown" in shaped["items"][-1]["note"]
    assert shaped["items"][0] == {"id": 0, "title": "t0"} and "next" not in shaped
    assert len(shape("x" * 5000)) < 1600
    text = for_model("github__list_issues", data)
    assert text.startswith('<tool_output tool="github__list_issues" trust="untrusted">') and "node_id" not in text
