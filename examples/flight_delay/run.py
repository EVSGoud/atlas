"""Narrated walkthrough of the flight-delay scenario (offline, no API key needed).

    python examples/flight_delay/run.py
"""
import asyncio
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))

from atlas.demo.flight import FLIGHT_REQUEST, USER, build  # noqa: E402
from atlas.models import Principal  # noqa: E402

LABELS = {
    "node_start": lambda e: f"▶ {e['node']:<26} {e['type']:<9} {e.get('tool') or ''}",
    "call_ok": lambda e: f"  ✓ {e['tool']} {e.get('branch') or ''}",
    "unexpected": lambda e: f"  ⚠ {e['node']} {e['branch']}: unexpected result '{e['outcome']}'",
    "call_failed": lambda e: f"  ✗ {e['tool']} {e['branch']}: {e['outcome']} ({e['error']})",
    "contingency": lambda e: f"  ↪ contingency (no LLM): {e['note']}",
    "repair_decision": lambda e: f"  🧠 scoped repair → {e['action']}: {e['reason']}",
    "patched": lambda e: f"  ⤷ branch patched, added {e['added']}",
    "judgment": lambda e: f"  🧠 judgment: {e['output'].get('reason', '')}",
    "quarantined": lambda e: f"  🛡 tool output quarantined: {e['flags']}",
    "paused": lambda e: f"⏸ paused for {e['kind']} at {e['node']}",
    "approval_decision": lambda e: f"👤 decision: reject={e['reject']} cancel={e['cancel']}",
    "compensate": lambda e: f"  ↩ saga: {e['compensate']} undoes {e['tool']} ({'ok' if e['ok'] else 'FAILED'})",
    "run_done": lambda e: f"■ done: {e['tool_calls']} tool calls, {e['llm_calls']} LLM calls",
}


def show(trace, start=0):
    for e in trace[start:]:
        fn = LABELS.get(e["event"])
        if fn:
            print(fn(e))
    return len(trace)


async def main():
    assistant, world, _ = build()
    me = Principal(user_id=USER, scopes=["chat", "runs"])
    print(f'User: "{FLIGHT_REQUEST}"\n')
    r = await assistant.handle(me, "session-1", FLIGHT_REQUEST)
    run = assistant.executor.runs[r["run_id"]]
    print("Plan:")
    for n in r["plan"]:
        print(f"  {n['id']:<26} {n['type']:<9} {n['tool'] or '':<24} deps={n['deps']}")
    print("\nExecution:")
    seen = show(run.trace)
    print("\nApproval request:")
    for item in r["pending"]["items"]:
        root = item["ctx"]["root"]
        moved = item["ctx"].get("n6")
        what = f"move to {moved['day']} {moved['start']}" if moved else "email proposing new times"
        print(f"  [{item['branch']}] {root['title']}: {what}")
    print('\nUser: "Keep the design review where it is, I\'ll join remotely. Rest is fine."\n')
    r = await assistant.approve(me, r["run_id"], reject_branches=["n5[evt_design]"])
    show(run.trace, seen)
    print(f"\nReply: {r['reply']}")
    print("\nWorld after:")
    for e in world.events.values():
        print(f"  {e['title']:<16} {e['day']:<9} {e['start']}")
    print(f"  emails sent: {[m['subject'] for m in world.sent]}")


if __name__ == "__main__":
    asyncio.run(main())
