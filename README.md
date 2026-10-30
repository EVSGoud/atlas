# Atlas

A multi-user personal AI assistant that plans before it acts.

- **Dynamic tool registry.** Built-in tools, user-added MCP servers and OpenAPI specs all become one `ToolCard` (what the model sees) plus a `Binding` (how the executor calls it). MCP lives only inside one adapter; the model never sees a server's tool list.
- **Discovery by meaning.** A BM25 router (vector search pluggable) picks tools per request and per plan step; a session tool cache keeps a fixed budget of pinned + recently used + freshly routed tools.
- **DAG planner and executor.** Requests become a graph of capability steps that are bound to tools, validated, and run in parallel waves.
- **Preemptive and reactive handling.** Checks run before every call (connected? arguments? policy? budget?). Surprises after a call escalate only as far as needed: retries → pre-planned contingencies (no LLM) → a scoped LLM repair limited to that branch → the user.
- **Sagas.** Every side-effecting tool declares a backup and an undo. Irreversible steps run last, after approval; rejected branches and cancelled runs roll back from a journal.
- **Permissions and guardrails.** Layered allow/ask/deny policies with argument constraints and grants; jailbreak checks on input; tool output treated as untrusted and quarantined if it carries instructions; tool-poisoning scan for user-added servers; secret redaction; budgets.
- **Service auth.** Scrypt passwords, short-lived JWTs, rotating refresh tokens, device tokens, scopes, lockout, rate limits.

See [`docs/COMPONENTS.md`](docs/COMPONENTS.md) for every component and what's built vs planned.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -q                                   # 26 tests, offline
python examples/flight_delay/run.py         # narrated end-to-end run
python -m atlas.api                         # API on http://127.0.0.1:8000/docs
```

The demo account for the API is `demo@atlas.local` / `demo-password-123`. To use Claude instead of the scripted demo LLM: `pip install -e ".[anthropic]"`, set `ANTHROPIC_API_KEY`, and run with `ATLAS_LLM=anthropic`.

## What the demo shows

> "My flight's delayed 3 hours. Sort out my afternoon meetings and let people know."

1. **Plan** (LLM call 1): 9-step DAG, independent steps in parallel.
2. **Judgment** (LLM call 2): which meetings clash with the new arrival.
3. **Design review**: no slot today → pre-planned contingency tries tomorrow. No LLM.
4. **Vendor call**: external calendar returns 403 → scoped repair (LLM call 3) patches only that branch to "email proposing times", rejoining the plan.
5. **Approval**: user rejects moving the design review → saga deletes its draft and restores the event.
6. **Pivot**: the two approved emails are sent. Total: 3 LLM calls.

## Layout

```
src/atlas/
  models.py            ToolCard, Binding, SagaSpec, Plan, PlanNode, Principal
  registry/            catalog (per-user, namespaced) + ingestion (MCP, OpenAPI)
  adapters/            native, http, mcp + credential vault interface
  router/              BM25 index, hybrid router, capability binding
  cache/               session tool cache (pinned / warm / fresh, budget, hysteresis)
  policy/              allow / ask / deny engine, argument constraints, grants, audit
  guardrails/          input guard, output guard, tool-poisoning scan, redaction
  planner/             planner (LLM), validator, ${ref} resolution
  executor/            DAG engine, reactive handler, saga journal
  llm/                 LLM interface (Claude + scripted), prompts and schemas
  auth/                service authentication
  api/                 FastAPI app
  demo/                offline flight-delay world
tests/                 scenario, components, API, live MCP round trip
```

## API

| Method | Path | Purpose |
|---|---|---|
| POST | `/auth/register`, `/auth/login`, `/auth/refresh`, `/auth/logout` | Accounts and tokens |
| POST | `/chat` | Send a message; returns the run (plan, status, pending approval/question/connect) |
| GET | `/runs/{id}`, `/runs/{id}/trace` | Run state and full trace |
| POST | `/runs/{id}/approve` | `{reject_branches, cancel, grant}` |
| POST | `/runs/{id}/answer` | Answer a pending question |
| POST | `/runs/{id}/undo` | Roll back a finished run |
| GET | `/tools` | Tools visible to the caller |
| POST | `/tools/mcp` | Add your own MCP server (`{app, url, auth_ref}`) |

## Next steps

Real connectors through Nango; Telegram channel; vector search; the local file companion; Postgres/Redis persistence; planner-level replanning on `escalate`; the proactive scheduler.
