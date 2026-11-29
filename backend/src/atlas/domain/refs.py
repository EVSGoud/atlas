"""`${node.field}` reference resolution."""
from __future__ import annotations

import re
from typing import Any

REF = re.compile(r"\$\{([a-zA-Z0-9_\-]+)((?:\.[a-zA-Z0-9_\-]+|\[\d+\])*)\}")


FILLER = {"none", "null", "n/a", "na", "-", ""}   # what small models write in a field they mean to leave empty


def no_loop(foreach: object) -> bool:
    """`foreach: "none"` is a model saying "don't repeat this step", not a broken reference."""
    return foreach is None or (isinstance(foreach, str) and foreach.strip().lower().rstrip(".") in FILLER)


class RefError(Exception):
    pass


def refs_in(value: Any) -> set[str]:
    """Root names referenced anywhere inside value."""
    out: set[str] = set()
    if isinstance(value, str):
        out |= {m.group(1) for m in REF.finditer(value)}
    elif isinstance(value, dict):
        for v in value.values():
            out |= refs_in(v)
    elif isinstance(value, list):
        for v in value:
            out |= refs_in(v)
    return out


def _walk(obj: Any, path: str, full: str) -> Any:
    for part in re.findall(r"\.([a-zA-Z0-9_\-]+)|\[(\d+)\]", path):
        key, idx = part
        try:
            obj = obj[int(idx)] if idx else obj[key]
        except (KeyError, IndexError, TypeError):
            raise RefError(f"cannot resolve {full}") from None
    return obj


def resolve(value: Any, scope: dict[str, Any]) -> Any:
    """Fill in ${step.field} references from earlier results. A value that is a whole reference keeps its type; one
    inside text is written in. RefError if one can't be found."""
    if isinstance(value, str):
        whole = REF.fullmatch(value)
        if whole:  # keep native type for whole-string references
            root = whole.group(1)
            if root not in scope:
                raise RefError(f"unknown reference {value}")
            return _walk(scope[root], whole.group(2), value)

        def sub(m: re.Match) -> str:
            if m.group(1) not in scope:
                raise RefError(f"unknown reference {m.group(0)}")
            return str(_walk(scope[m.group(1)], m.group(2), m.group(0)))
        return REF.sub(sub, value)
    if isinstance(value, dict):
        return {k: resolve(v, scope) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, scope) for v in value]
    return value
