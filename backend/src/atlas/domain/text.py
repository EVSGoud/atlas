"""Words out of text, for search: lower-cased, stop words dropped, plurals folded. Shared by the keyword index
(services/search/bm25.py) and the offline embedder (infra/embeddings), so both see the same words."""
import re

_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = {"a", "an", "the", "to", "of", "for", "and", "or", "in", "on", "my", "me", "i",
         "is", "it", "this", "that", "with", "by", "from", "at", "be", "as", "your", "you"}


def tokenize(text: str) -> list[str]:
    """The words of a text for search: lower-cased, common words dropped, plurals folded."""
    out = []
    for t in _TOKEN.findall(text.lower()):
        if t in _STOP:
            continue
        if len(t) > 4 and t.endswith("s"):   # crude plural folding: slots -> slot
            t = t[:-1]
        out.append(t)
    return out
