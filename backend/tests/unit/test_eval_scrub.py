"""Eval results are committed: they must not name the person or the computer that produced them."""
import json
from pathlib import Path

from evals.hosted import scrub


def test_the_home_folder_is_replaced_however_it_is_written():
    home = str(Path.home())
    raw = json.dumps({"a": home + "\Downloads\109.pdf", "b": home.replace("\\", "/") + "/x"})
    out = scrub(raw)
    assert home not in out and home.replace("\\", "/") not in out and home.replace("\\", "\\\\") not in out
    assert json.loads(out)["a"].startswith("~")
