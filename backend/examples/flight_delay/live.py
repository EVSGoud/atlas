"""The flight-delay scenario with a real model: your LLM plans, judges and repairs; Gmail,
Calendar and flights are still the mock apps (SQLite in a temp folder, nothing real is sent).

    python examples/flight_delay/live.py                                   # uses ANTHROPIC_API_KEY
    python examples/flight_delay/live.py --provider openai --model gpt-4o-mini   # uses OPENAI_API_KEY
    python examples/flight_delay/live.py --provider openai_compatible \\
        --base-url http://localhost:11434/v1 --model llama3.1 --json-mode  # Ollama, no key
    python examples/flight_delay/live.py --provider openai_compatible \\
        --base-url https://openrouter.ai/api/v1 --model <model> --api-key <key>

Add --yes to approve everything without prompting.
"""
import argparse
import asyncio
import json
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

import httpx  # noqa: E402

from atlas.api.app import create_app  # noqa: E402
from atlas.cli import migrate  # noqa: E402
from atlas.container import Container  # noqa: E402
from atlas.core.config import Settings  # noqa: E402
from examples.flight_delay.run import show  # noqa: E402
from examples.flight_delay.world import FLIGHT_REQUEST, seed_user  # noqa: E402

DEFAULT_MODELS = {"anthropic": ("claude-sonnet-5-5", "claude-haiku-5-5")}
KEY_ENV = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--provider", choices=["anthropic", "openai", "openai_compatible"])
    ap.add_argument("--model", help="main model, used for planning")
    ap.add_argument("--small-model", help="model for judgment and repair (default: anthropic haiku, else --model)")
    ap.add_argument("--base-url", default="")
    ap.add_argument("--api-key", help="default: ATLAS_LIVE_API_KEY, then ANTHROPIC_API_KEY / OPENAI_API_KEY")
    ap.add_argument("--json-mode", action="store_true", help="for models without tool calling")
    ap.add_argument("--message", default=FLIGHT_REQUEST)
    ap.add_argument("--yes", action="store_true", help="approve everything without prompting")
    a = ap.parse_args()
    if not a.provider:
        a.provider = next((p for p, env in KEY_ENV.items() if os.environ.get(env)), None)
        if not a.provider:
            ap.error("set ANTHROPIC_API_KEY or OPENAI_API_KEY, or pass --provider (see --help)")
    a.api_key = a.api_key or os.environ.get("ATLAS_LIVE_API_KEY") or os.environ.get(KEY_ENV.get(a.provider, ""), "")
    main_default, small_default = DEFAULT_MODELS.get(a.provider, (None, None))
    a.model = a.model or main_default
    if not a.model:
        ap.error(f"--model is required for {a.provider}")
    a.small_model = a.small_model or (small_default if a.model == main_default else None)
    if a.provider == "openai_compatible" and not a.base_url:
        ap.error("--base-url is required for openai_compatible (e.g. http://localhost:11434/v1)")
    if a.provider != "openai_compatible" and not a.api_key:
        ap.error(f"no API key: set {KEY_ENV[a.provider]} or pass --api-key")
    return a


def print_world(w) -> None:  # type: ignore[no-untyped-def]
    for e in w.events.values():
        print(f"  {e['title']:<16} {e['day']:<9} {e['start']}")
    for d in w.drafts.values():
        print(f"  draft to {d['to']}: {d['subject']!r}")
    for m in w.sent:
        print(f"  sent to {m['to']}: {m['subject']!r}")


def ask(prompt: str, auto: str, yes: bool) -> str:
    if yes:
        print(f"{prompt}{auto}  (--yes)")
        return auto
    return input(prompt).strip()


async def main() -> None:
    a = parse_args()
    tmp = pathlib.Path(tempfile.mkdtemp())
    settings = Settings(mode="local", data_dir=tmp, database_url=f"sqlite+aiosqlite:///{tmp / 'atlas.db'}",
                        max_llm_calls_per_run=20)               # real models may need a repair or two more
    migrate(settings.database_url)
    c = Container(settings, plugins=["examples.flight_delay.world:register_live"])
    app = create_app(c, run_startup=False)
    await c.startup()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://atlas",
                                 timeout=600) as http:
        uid = (await http.post("/v1/auth/register", json={"email": "me@demo.io", "password": "demo-password-1"})).json()["user_id"]
        tok = (await http.post("/v1/auth/login", json={"email": "me@demo.io", "password": "demo-password-1"})).json()
        h = {"Authorization": f"Bearer {tok['access_token']}"}
        await seed_user(c, uid)

        mode = "json" if a.json_mode else "tools"
        for role, model in (("main", a.model), ("small", a.small_model)):
            if not model:
                continue
            r = await http.post("/v1/models", headers=h, json={
                "name": f"{role} {model}", "provider": a.provider, "role": role, "model": model,
                "api_key": a.api_key, "base_url": a.base_url, "structured_mode": mode})
            r.raise_for_status()
            test = (await http.post(f"/v1/models/{r.json()['id']}/test", headers=h)).json()
            print(f"Model ({role}): {a.provider} {model} → {'ok' if test['ok'] else 'FAILED: ' + test.get('error', '')}")
            if not test["ok"]:
                return

        print(f'\nUser: "{a.message}"\n')
        r = (await http.post("/v1/chat?wait=true", json={"session_id": "s1", "message": a.message}, headers=h)).json()
        if r.get("plan"):
            print("Plan:")
            for n in r["plan"]:
                print(f"  {n['id']:<26} {n['type']:<9} {n['tool'] or '':<24} deps={n['deps']}")
        print("\nExecution:")
        seen = 0
        while True:
            if r.get("run_id"):
                seen = show((await http.get(f"/v1/runs/{r['run_id']}/trace", headers=h)).json(), seen)
            p = r.get("pending")
            if r.get("status") != "waiting" or not p:
                break
            if p["kind"] == "approval":
                print(f"\n{p['message']}\nWorld so far:")
                print_world(c.demo_world)
                branches = sorted({i["branch"] for i in p["items"] if i.get("branch")})
                if branches:
                    print(f"Branches: {', '.join(branches)}")
                ans = ask("Enter to approve all, branch names (comma-separated) to reject, or 'cancel': ", "", a.yes)
                body = {"cancel": True} if ans == "cancel" else \
                       {"reject_branches": [b.strip() for b in ans.split(",") if b.strip()]}
                r = (await http.post(f"/v1/runs/{r['run_id']}/approve?wait=true", json=body, headers=h)).json()
            elif p["kind"] == "question":
                print(f"\n❓ {p['question']}")
                ans = ask("Your answer: ", "skip it", a.yes) or "skip it"
                r = (await http.post(f"/v1/runs/{r['run_id']}/answer?wait=true", json={"text": ans}, headers=h)).json()
            else:
                print(f"\nPaused for {p['kind']}: {json.dumps(p, default=str)[:300]}")
                break

        print(f"\nStatus: {r.get('status')}")
        print(f"Reply: {r.get('reply', '')}")
        for err in r.get("errors") or []:
            print(f"  error: {err}")
        print("\nWorld after:")
        print_world(c.demo_world)
    await c.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
