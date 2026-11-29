"""Layered permission policy: allow / ask / deny, with argument constraints and grants.

Most restrictive effect wins: deny > ask > allow.
Checked at bind time (can this tool be offered at all?) and at execute time
(with the real arguments).
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal

import yaml

from atlas.domain.models import Principal, Risk, ToolCard


class Effect(str, Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


_RANK = {Effect.ALLOW: 0, Effect.ASK: 1, Effect.DENY: 2}

DEFAULT_BY_RISK = {
    Risk.READ: Effect.ALLOW,
    Risk.WRITE: Effect.ALLOW,
    Risk.SEND: Effect.ASK,
    Risk.DESTRUCTIVE: Effect.ASK,
    Risk.FINANCIAL: Effect.DENY,     # hard stop: the agent never moves money
}

_RECIPIENT_FIELDS = ("to", "cc", "bcc", "recipients", "attendees", "emails")
_PATH_FIELDS = ("path", "paths", "file", "files", "folder")
_PLACE_FIELDS = _RECIPIENT_FIELDS + _PATH_FIELDS + ("url", "link", "endpoint", "target", "channel", "chat_id", "host",
                                                  "domain", "dst", "destination", "phone", "number")


@dataclass
class Rule:
    tool: str                                   # glob, e.g. "gmail__*"
    effect: Effect
    layer: Literal["org", "user"] = "user"
    owner: str | None = None                    # user_id for user-layer rules; None = everyone
    context: Literal["any", "interactive", "scheduled"] = "any"
    when: dict[str, Any] = field(default_factory=dict)
    reason: str = ""

    def matches(self, principal: Principal, card: ToolCard, args: dict[str, Any] | None) -> bool:
        """Whether this rule applies to this call: the person, the tool name pattern, the context and the argument conditions."""
        if self.owner and self.owner != principal.user_id:
            return False
        if not fnmatch.fnmatch(card.name, self.tool):
            return False
        if self.context != "any" and self.context != principal.context:
            return False
        if not self.when:
            return True
        if args is None:          # bind time: conditional rules can't be decided yet
            return False
        return all(_condition(k, v, args) for k, v in self.when.items())

    @property
    def unconditional(self) -> bool:
        """Whether the rule applies whatever the arguments."""
        return not self.when


def _flatten_strings(v: Any) -> Iterable[str]:
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from _flatten_strings(x)
    elif isinstance(v, (list, tuple)):
        for x in v:
            yield from _flatten_strings(x)


def _condition(name: str, value: Any, args: dict[str, Any]) -> bool:
    if name == "recipients_outside":
        domains = [d.lower().lstrip("@") for d in value]
        addrs = [s for f in _RECIPIENT_FIELDS for s in _flatten_strings(args.get(f)) if "@" in s]
        return any(not any(a.lower().endswith("@" + d) for d in domains) for a in addrs)
    if name == "path_outside":
        paths = [s for f in _PATH_FIELDS for s in _flatten_strings(args.get(f))]
        return any(not any(p.startswith(prefix) for prefix in value) for p in paths)
    if name == "amount_over":
        try:
            return float(args.get("amount", 0)) > float(value)
        except (TypeError, ValueError):
            return True
    if name == "arg_equals":
        return all(args.get(k) == v for k, v in value.items())
    raise ValueError(f"unknown policy condition {name!r}")


@dataclass
class Decision:
    effect: Effect
    reasons: list[str]


@dataclass
class Grant:
    user_id: str
    tool: str
    lifetime: Literal["once", "session", "always"]
    session_id: str | None = None
    created: float = field(default_factory=time.time)
    scope: str = ""                # where the allowed call went (see destination); "" = anywhere this tool goes


class PolicyEngine:
    def __init__(self, rules: list[Rule] | None = None) -> None:
        self.rules = rules or []
        self.grants: list[Grant] = []
        self.audit: list[dict[str, Any]] = []

    @classmethod
    def from_yaml(cls, text: str) -> PolicyEngine:
        """An engine from rules written in YAML."""
        raw = yaml.safe_load(text) or []
        return cls([Rule(tool=r["tool"], effect=Effect(r["effect"]), layer=r.get("layer", "user"),
                         owner=r.get("owner"), context=r.get("context", "any"),
                         when=r.get("when", {}), reason=r.get("reason", "")) for r in raw])

    # ---- bind time ----
    def can_offer(self, principal: Principal, card: ToolCard) -> bool:
        """False only if an unconditional deny applies (or the risk default is deny)."""
        if DEFAULT_BY_RISK[card.risk] is Effect.DENY:
            return False
        return not any(r.effect is Effect.DENY and r.unconditional and r.matches(principal, card, None)
                       for r in self.rules)

    # ---- execute time ----
    def evaluate(self, principal: Principal, card: ToolCard, args: dict[str, Any],
                 session_id: str | None = None, *, record: bool = True) -> Decision:
        """Allow, ask or deny for this call: the default for the tool's risk, then the rules that match, then any grant
        the person gave; with the reasons, recorded for the audit."""
        default = DEFAULT_BY_RISK[card.risk]
        effect = default
        reasons = [f"default for {card.risk.value}: {default.value}"]
        matched = [r for r in self.rules if r.matches(principal, card, args)]
        for r in matched:
            reasons.append(f"{r.layer} rule {r.tool}: {r.effect.value}" + (f" ({r.reason})" if r.reason else ""))
        restrictive = [r.effect for r in matched if r.effect is not Effect.ALLOW]
        if restrictive:
            effect = max([default, *restrictive], key=_RANK.__getitem__)
        elif default is Effect.ASK and any(r.effect is Effect.ALLOW and r.layer == "user" for r in matched):
            # a user's own allow rule may relax a *default* ask; never a deny, never a rule-imposed ask
            effect = Effect.ALLOW
        if effect is Effect.ASK and self._granted(principal.user_id, card.name, session_id, args,
                                                  card.binding.destination_args):
            effect = Effect.ALLOW
            reasons.append("user grant")
        decision = Decision(effect, reasons)
        if record:
            self.audit.append({"t": time.time(), "user": principal.user_id, "tool": card.name,
                               "effect": effect.value, "reasons": reasons, "context": principal.context})
        return decision

    # ---- grants ----
    def grant(self, user_id: str, tool: str, lifetime: Literal["once", "session", "always"],
              session_id: str | None = None, args: dict[str, Any] | None = None, fields: list[str] | None = None) -> None:
        """Allowing a call, and calls like it. Given the call's arguments, "like it" means the same tool going to the
        same place (recipients, address, path): allowing an email to Sam doesn't allow one to anyone else."""
        self.grants.append(Grant(user_id, tool, lifetime, session_id,
                                 scope=destination(args, fields) if args is not None else ""))

    def granted(self, user_id: str, tool: str, session_id: str | None, args: dict[str, Any] | None = None,
                fields: list[str] | None = None) -> bool:
        """A standing (session or always) grant, without using up a one-time one."""
        return any(g.user_id == user_id and g.tool == tool and _covers(g, args, fields) and (g.lifetime == "always" or
                   (g.lifetime == "session" and g.session_id == session_id)) for g in self.grants)

    def _granted(self, user_id: str, tool: str, session_id: str | None, args: dict[str, Any] | None = None,
                 fields: list[str] | None = None) -> bool:
        for g in list(self.grants):
            if g.user_id != user_id or g.tool != tool or not _covers(g, args, fields):
                continue
            if g.lifetime == "always":
                return True
            if g.lifetime == "session" and g.session_id == session_id:
                return True
            if g.lifetime == "once":
                self.grants.remove(g)
                return True
        return False


def destination(args: dict[str, Any], fields: list[str] | None = None) -> str:
    """Where a call goes, as a short fingerprint of the arguments that say so: the ones the tool names, or else the usual
    recipient, address and path names. A call with none of them is fingerprinted whole, so allowing it allows exactly
    that call again, never anything the tool might send somewhere else."""
    names = {f.lower() for f in fields} if fields else set(_PLACE_FIELDS)
    places = sorted((k, sorted(str(x).strip().lower() for x in _flatten_strings(v)))
                    for k, v in args.items() if k.lower() in names)
    if not places:
        return "x" + hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode()).hexdigest()[:15]
    return hashlib.sha256(json.dumps(places).encode()).hexdigest()[:16]


def _covers(g: Grant, args: dict[str, Any] | None, fields: list[str] | None = None) -> bool:
    return not g.scope or (args is not None and destination(args, fields) == g.scope)
