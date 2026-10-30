"""Narrated walkthrough of the flight-delay scenario, fully offline (SQLite in a temp folder,
scripted LLM, mock Gmail/Calendar). Exercises the real stack: API, DB, queue, executor.

    python examples/flight_delay/run.py
"""
import asyncio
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
from examples.flight_delay.world import FLIGHT_REQUEST, seed_user  # noqa: E402

LABELS = {
    "node_start": lambda e: f"▶ {e['node']:<26} {e['type']:<9} {e.get('tool') or ''}",
    "call_ok": lambda e: f"  ✓ {e['tool']} {e.get('branch') or ''}",
    "unexpected": lambda e: f"  ⚠ {e['node']} {e['branch']}: unexpected result '{e['outcome']}'",
    "call_failed": lambda e: f"  ✗ {e['tool']} {e['branch']}: {e['outcome']} ({e['error']})",
    "contingency": lambda e: f"  ↪ contingency (no LLM): {e['note']}",
    "repair_decision": lambda e: f"  🧠 scoped repair → {e['action']}: {e['reason']}",
    "patched": lambda e: f"  ⤷ branch patched, added {e['added']}",
    "judgment": lambda e: f"  🧠 judgment: {e['output'].get('reason', '')}",
    "paused": lambda e: f"⏸ paused for {e['kind']} at {e['node']}",
    "approval_decision": lambda e: f"👤 decision: reject={e['reject']} cancel={e['cancel']}",
    "compensate": lambda e: f"  ↩ saga: {e['compensate']} undoes {e['tool']} ({'ok' if e['ok'] else 'FAILED'})",
    "run_done": lambda e: f"■ done: {e['tool_calls']} tool calls, {e['llm_calls']} LLM calls",
}


def show(trace, start=0):
    for e in trace[start:]:
        if e["event"] in LABELS:
            print(LABELS[e["event"]](e))
    return len(trace)


async def main():
    tmp = pathlib.Path(tempfile.mkdtemp())
    settings = Settings(mode="local", data_dir=tmp, database_url=f"sqlite+aiosqlite:///{tmp / 'atlas.db'}")
    migrate(settings.database_url)
    c = Container(settings, plugins=["examples.flight_delay.world"], retry_delay=0)
    app = create_app(c, run_startup=False)
    await c.startup()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://atlas") as http:
        uid = (await http.post("/v1/auth/register", json={"email": "me@demo.io", "password": "demo-password-1"})).json()["user_id"]
        tok = (await http.post("/v1/auth/login", json={"email": "me@demo.io", "password": "demo-password-1"})).json()
        h = {"Authorization": f"Bearer {tok['access_token']}"}
        await seed_user(c, uid)
        hits = (await http.get("/v1/tools/search", params={"q": "is my flight late?"}, headers=h)).json()
        print(f"Semantic tool search 'is my flight late?' → {[t['name'] for t in hits[:3]]}\n")
        print(f'User: "{FLIGHT_REQUEST}"\n')
        r = (await http.post("/v1/chat?wait=true", json={"session_id": "s1", "message": FLIGHT_REQUEST}, headers=h)).json()
        print(f"Loaded tool set this turn: {r['loaded_tools']}\n\nPlan:")
        for n in r["plan"]:
            print(f"  {n['id']:<26} {n['type']:<9} {n['tool'] or '':<24} deps={n['deps']}")
        print("\nExecution:")
        trace = (await http.get(f"/v1/runs/{r['run_id']}/trace", headers=h)).json()
        seen = show(trace)
        print("\nApproval request:")
        for item in r["pending"]["items"]:
            moved = item["ctx"].get("n6")
            what = f"move to {moved['day']} {moved['start']}" if moved else "email proposing new times"
            print(f"  [{item['branch']}] {item['ctx']['root']['title']}: {what}")
        print('\nUser: "Keep the design review where it is. Rest is fine."\n')
        r = (await http.post(f"/v1/runs/{r['run_id']}/approve?wait=true", json={"reject_branches": ["n5[evt_design]"]},
                             headers=h)).json()
        show((await http.get(f"/v1/runs/{r['run_id']}/trace", headers=h)).json(), seen)
        print(f"\nReply: {r['reply']}\n\nWorld after:")
        for e in c.demo_world.events.values():
            print(f"  {e['title']:<16} {e['day']:<9} {e['start']}")
        print(f"  emails sent: {[m['subject'] for m in c.demo_world.sent]}")
    await c.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
