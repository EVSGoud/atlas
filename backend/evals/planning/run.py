"""Planning eval: how well a model turns requests into plans with Atlas's real tools, menu and planner.

    cd backend
    python -m evals.planning.run --model qwen2.5:7b --model qwen3:8b
    python -m evals.planning.run --model qwen3:8b --think          # let a thinking model reason first
    python -m evals.planning.run --model qwen3:8b --only disk,lease_deposit --repeat 3

Each run builds a throwaway Atlas (temporary data folder and a small sample folder for the laptop tools),
then for every case does what a chat does up to the plan: tool search, the session's tool menu, the planner
(with its expansion and fix-up turns) and validation. Nothing is executed. A case passes when the outcome
is right (a plan, or a refusal for things no tool can do), the plan uses a tool from every 'must' group,
none from 'must_not', and the arguments contain what 'args' asks for.

Models run one after another; each is loaded once before its cases (load time isn't counted) and unloaded
after, so two never share the GPU. Results go to evals/planning/results/<model>.json as well as the screen.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from atlas.cli import migrate
from atlas.container import Container
from atlas.core.config import Settings
from atlas.domain.models import NodeType, Principal
from atlas.domain.session_cache import SessionToolCache
from atlas.infra.embeddings.providers import HashingEmbedder
from atlas.infra.llm.providers import ChatProvider, RoleLLM
from atlas.services.planner import OutOfScope, PlanningError
from evals import hosted

HERE = Path(__file__).parent
SAMPLE_FILES = {
    "lease-notes.txt": "Lease agreement for 12 Oak Street. Monthly rent is 1200 dollars. The security deposit is "
                       "1800 dollars, refundable within 30 days of move-out.",
    "todo.md": "# Todo\n- renew passport\n- call the dentist\n- buy groceries",
    "invoice-sam.txt": "Invoice #42 for Sam. Web design work, total 950 dollars, due December 1.",
    "Documents/resume.pdf": "%PDF-1.4 (sample)",
}


def score(case: dict[str, Any], outcome: str, tools: list[str], args: dict[str, list[dict[str, Any]]]) -> list[str]:
    """Why the case failed; empty when it passed. Outcomes: plan, partial (asks, then does only what it can),
    refused, invalid, error."""
    expect = case.get("expect", "plan")
    accepted = {"refuse": "refused"}.get(expect, expect) if isinstance(expect, str) else None
    allowed = {accepted} if accepted else {{"refuse": "refused"}.get(e, e) for e in expect}
    if outcome not in allowed:
        return [f"expected {' or '.join(sorted(allowed))}, got {outcome} {tools if tools else ''}".rstrip()]
    if outcome == "refused":
        return []
    why = [f"needs one of {group}" for group in case.get("must", []) if not set(group) & set(tools)]
    why += [f"used {t}" for t in case.get("must_not", []) if t in tools]
    for tool, wanted in (case.get("args") or {}).items():
        calls = args.get(tool) or []
        if not calls:
            continue                                       # a missing tool is already reported above
        for name, sub in wanted.items():
            if not any(sub.lower() in json.dumps(c.get(name, "")).lower() for c in calls):
                why.append(f"{tool}.{name} should contain {sub!r}, got {[c.get(name) for c in calls]}")
    return why


async def run_model(model: str, cases: list[dict[str, Any]], *, think: bool, repeat: int, base_url: str,
                    provider: str = hosted.LOCAL, api_key: str = "") -> dict[str, Any]:
    tmp = Path(tempfile.mkdtemp(prefix="atlas-eval-"))
    root = tmp / "files"
    for rel, text in SAMPLE_FILES.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    (root / "Temp").mkdir()
    db = f"sqlite+aiosqlite:///{(tmp / 'atlas.db').as_posix()}"
    migrate(db)
    settings = Settings(data_dir=tmp / "data", database_url=db, keychain=False, laptop_root=root)
    c = Container(settings, plugins=settings.plugins)
    async with c.db.session() as s:
        await c.catalog.sync_natives(s, c.natives, HashingEmbedder())
        owner = await c.desktop.owner(s)  # type: ignore[union-attr]
        await s.commit()
    principal = Principal(user_id=owner.id, scopes=list(owner.scopes or []), channel="desktop")
    cfg = hosted.config(provider, model, base_url, api_key, think=think, context_tokens=settings.ollama_context_tokens,
                        keep_alive="10m", temperature=settings.ollama_temperature)
    llm = RoleLLM(ChatProvider(cfg))
    c.models.llm_override = lambda uid: llm

    loaded: dict[str, Any] = {}
    if provider == hosted.LOCAL:
        async with httpx.AsyncClient(timeout=300) as http:      # load the model now, so no case pays for it
            await http.post(f"{base_url}/api/chat", json={"model": model, "stream": False, "keep_alive": "10m",
                                                         "messages": [{"role": "user", "content": "hi"}],
                                                         "options": {"num_predict": 1, "num_ctx": cfg.context_tokens}})
            ps = (await http.get(f"{base_url}/api/ps")).json()
        loaded = next((m for m in ps.get("models", [])
                       if model in (m.get("name"), m.get("model")) or m.get("name") == f"{model}:latest"), {})
    on_gpu = round(100 * loaded.get("size_vram", 0) / max(loaded.get("size", 1), 1))

    results = []
    async with c.db.session() as s:
        models = await c.models.for_user(s, owner.id)
        ctx = await c.assistant.context(s, principal, models)
        await ctx.router.search("warm up", k=1)                  # load the embedder before timing anything
        for case in cases:
            for attempt in range(repeat):
                llm.timings = []
                raw: list[dict[str, Any]] = []
                real = ChatProvider.json

                async def spy(self, *, system, user, schema, purpose="respond", _real=real, _raw=raw):  # type: ignore[no-untyped-def]
                    out = await _real(self, system=system, user=user, schema=schema, purpose=purpose)
                    _raw.append(out)
                    return out
                ChatProvider.json = spy  # type: ignore[method-assign]
                started = time.perf_counter()
                tools: list[str] = []
                args: dict[str, list[dict[str, Any]]] = {}
                detail: Any = None
                try:
                    hits = await ctx.router.search(case["request"], k=settings.tool_budget)
                    menu = SessionToolCache(pinned=[], budget=settings.tool_budget).assemble([h.name for h in hits])
                    plan = await c.planner.plan(ctx, case["request"], None, loaded=menu)
                    outcome = "partial" if plan.unsupported else "plan"
                    for n in plan.nodes:
                        if n.type is NodeType.TOOL and n.tool:
                            tools.append(n.tool)
                            args.setdefault(n.tool, []).append(n.args)
                    detail = [(n.type.value, n.capability, n.tool, n.args) for n in plan.nodes]
                except OutOfScope as e:
                    outcome, detail = "refused", [g.need for g in e.gaps] or e.reason
                except PlanningError as e:
                    outcome, detail = "invalid", e.errors
                except Exception as e:  # noqa: BLE001  a model that can't produce the JSON at all
                    outcome, detail = "error", f"{type(e).__name__}: {e}"[:300]
                finally:
                    ChatProvider.json = real  # type: ignore[method-assign]
                elapsed = time.perf_counter() - started
                why = score(case, outcome, tools, args)
                planned_and_missing = sum(1 for r in raw if r.get("nodes") and (r.get("missing") or any(
                    str(n.get("tool", "")).strip().lower() in ("none", "") for n in r.get("needs") or [] if isinstance(n, dict))))
                results.append({
                    "id": case["id"], "split": case.get("split", "dev"), "attempt": attempt, "pass": not why,
                    "why": why, "outcome": outcome,
                    "tools": tools, "detail": detail, "seconds": round(elapsed, 2), "llm_calls": len(llm.timings),
                    "out_tokens": sum(t.get("out") or 0 for t in llm.timings),
                    "write_s": round(sum(t.get("write_s") or 0 for t in llm.timings), 2),
                    "extra_tools": [t for t in tools if not any(t in g for g in case.get("must", []))],
                    "planned_and_missing": planned_and_missing})
                mark = "PASS" if not why else "FAIL"
                shown = tools if outcome == "plan" else f"{outcome} {tools}" if tools else outcome
                print(f"  {mark} {case['id']:<18} {elapsed:5.1f}s  calls={len(llm.timings)}  "
                      f"{shown}{'  <- ' + '; '.join(why) if why else ''}", flush=True)

    if provider == hosted.LOCAL:
        async with httpx.AsyncClient(timeout=60) as http:        # free the GPU for the next model
            await http.post(f"{base_url}/api/generate", json={"model": model, "keep_alive": 0})
    await c.db.dispose()
    return {"model": model, "think": think, "gpu_percent": on_gpu, "size_gb": round(loaded.get("size", 0) / 1e9, 1),
            "results": results}


def summary(run: dict[str, Any]) -> dict[str, Any]:
    rs = run["results"]
    secs = [r["seconds"] for r in rs]
    toks = [r["out_tokens"] for r in rs if r["out_tokens"]]
    write = sum(r["write_s"] for r in rs)
    split = {s: [r for r in rs if r.get("split", "dev") == s] for s in ("dev", "heldout", "added")}
    return {
        "model": run["model"] + (" (thinking)" if run["think"] else ""), "on GPU": f"{run['gpu_percent']}%",
        "memory": f"{run['size_gb']} GB", "passed": f"{sum(r['pass'] for r in rs)}/{len(rs)}",
        **{s: f"{sum(r['pass'] for r in part)}/{len(part)}" for s, part in split.items() if part},
        "median s": round(statistics.median(secs), 1), "p90 s": round(sorted(secs)[int(0.9 * (len(secs) - 1))], 1),
        "LLM calls": sum(r["llm_calls"] for r in rs), "tokens/plan": round(statistics.mean(toks)) if toks else 0,
        "tok/s": round(sum(toks) / write) if write else 0,
        "invalid/err": sum(r["outcome"] in ("invalid", "error") for r in rs),
        "wrong refusals": sum(r["outcome"] == "refused" and not r["pass"] for r in rs),
        "extra steps": sum(len(r["extra_tools"]) for r in rs if r["outcome"] == "plan"),
        "planned+missing": sum(r["planned_and_missing"] for r in rs),
    }


def table(rows: list[dict[str, Any]]) -> str:
    cols = list(rows[0])
    width = {k: max(len(k), *(len(str(r[k])) for r in rows)) for k in cols}
    line = " | ".join(k.ljust(width[k]) for k in cols)
    return "\n".join([line, "-" * len(line)] + [" | ".join(str(r[k]).ljust(width[k]) for k in cols) for r in rows])


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model", action="append", required=True, help="an Ollama model; repeat to compare")
    p.add_argument("--think", action="store_true", help="let thinking models reason before answering")
    p.add_argument("--repeat", type=int, default=1, help="runs per case (temperature is 0, so 1 is usually enough)")
    p.add_argument("--only", default="", help="comma-separated case ids")
    p.add_argument("--split", choices=["dev", "heldout", "added", "all"], default="all", help="which cases to run")
    p.add_argument("--tag", default="", help="suffix for the result files, so two prompt versions don't overwrite each other")
    p.add_argument("--base-url", default="http://localhost:11434")
    hosted.add_arguments(p)
    a = p.parse_args()
    api_key = hosted.key_from(a.api_key_env, a.provider)
    cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))["cases"]
    if a.only:
        keep = set(a.only.split(","))
        cases = [c for c in cases if c["id"] in keep]
    if a.split != "all":
        cases = [c for c in cases if c.get("split", "dev") == a.split]
    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    runs = []
    for model in a.model:
        print(f"\n=== {model}{' (thinking)' if a.think else ''}: {len(cases)} cases x {a.repeat}", flush=True)
        run = await run_model(model, cases, think=a.think, repeat=a.repeat, base_url=a.base_url,
                          provider=a.provider, api_key=api_key)
        runs.append(run)
        name = model.replace(":", "_").replace("/", "_") + ("_think" if a.think else "") + (f"_{a.tag}" if a.tag else "")
        (out_dir / f"{name}.json").write_text(hosted.scrub(json.dumps(run, indent=1, default=str)), encoding="utf-8")
    print("\n" + table([summary(r) for r in runs]))


if __name__ == "__main__":
    asyncio.run(main())
