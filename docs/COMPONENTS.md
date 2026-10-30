# Atlas — Components and Technical Concepts

Atlas is a multi-user personal AI assistant. Users connect their own apps, files and
custom tools; a planner turns each request into a DAG; an executor runs it with
preemptive checks, reactive repair, saga-style rollback and layered permissions.

Status legend: **[built]** exists in this repo · **[stub]** interface + minimal version ·
**[planned]** designed, not yet written.

---

## 1. Service layer

| Component | What it does | Status |
|---|---|---|
| API gateway (`atlas.api`) | FastAPI app: `/auth/*`, `/chat`, `/runs/{id}`, `/runs/{id}/approve`, `/tools/mcp` | [built] |
| Service auth (`atlas.auth`) | Users, password hashing (scrypt), short-lived JWT access tokens, refresh tokens, API keys for devices | [built] |
| Rate limiting | Per-user token bucket on chat and tool registration | [built] |
| Channel adapters | Telegram / WhatsApp / web normalized to one message format | [planned] |
| Tenancy | Every record carries `user_id`; catalog, journal, grants, memory are per-user | [built] |

**Service auth concepts**
- Passwords hashed with scrypt + per-user salt; never stored or logged in clear.
- Access token: JWT (HS256 in dev, RS256/EdDSA in prod), 15 min lifetime, carries `sub`, `scopes`, `jti`.
- Refresh token: opaque, stored hashed, rotated on every use, revocable.
- Every request resolves to a `Principal(user_id, scopes, channel)`; nothing downstream trusts user IDs from the request body.
- Device tokens for the local companion: separate scope (`device:files`), revocable per device.
- Production additions [planned]: OAuth login (Google/GitHub), 2FA, account lockout, audit of logins.

## 2. Tool registry (`atlas.registry`, `atlas.models`)

| Component | What it does | Status |
|---|---|---|
| ToolCard | Discovery half: name, description, enriched description, example queries, schema, tags, risk | [built] |
| Binding | Execution half: `kind` (native/http/mcp), endpoint, method, arg placement, auth ref, timeout, retries, idempotency, expected output, postconditions, saga spec | [built] |
| Catalog | Per-user + system tools, namespaced names (`app__tool`), schema hashing, enable/disable | [built] |
| Ingestion | Native decorator, MCP `tools/list`, OpenAPI operations → ToolCards | [built] native + MCP, [stub] OpenAPI |
| Enrichment | LLM rewrites descriptions, writes example queries and tags | [stub] (hook present) |
| Refresh job | Re-lists MCP servers, re-enriches on schema change | [planned] |

## 3. Adapters (`atlas.adapters`)

One interface: `call(card, binding, args, ctx) -> ToolResult`.

| Adapter | Calls | Status |
|---|---|---|
| Native | Python async function | [built] |
| HTTP | REST endpoint from the binding (path/query/body placement, auth header injection) | [built] |
| MCP | MCP client `call_tool` on the bound server, per-user session | [built] |

MCP exists only inside the MCP adapter. The model never sees an MCP server's tool list.

## 4. Discovery (`atlas.router`, `atlas.cache`)

| Component | What it does | Status |
|---|---|---|
| Need splitter | Breaks a request into capability needs (LLM or heuristic) | [built] (planner emits capabilities per node) |
| Tool index | BM25 over name + descriptions + example queries + tags | [built] |
| Vector index | Embeddings, fused with BM25 via reciprocal rank fusion | [stub] (fusion code present, embedder pluggable) |
| Permission filter | Denied tools never reach the planner | [built] |
| Session tool cache | Pinned + warm + fresh slots, fixed budget, recency/frequency/success scoring, hysteresis | [built] |
| `find_tools` | Pinned meta-tool so the model can pull more tools | [built] |

## 5. Planning and execution (`atlas.planner`, `atlas.executor`)

| Component | What it does | Status |
|---|---|---|
| Planner | LLM → DAG JSON of capability nodes with deps, `foreach`, contingencies, judgment and approval nodes | [built] |
| Binder | Router resolves each node's capability to a concrete tool | [built] |
| Validator | Cycles, unresolved refs, unknown tools, saga ordering (pivot after compensatables), approval before pivots | [built] |
| DAG executor | Wave scheduling, parallel ready nodes, `${ref}` resolution, `foreach` fan-out | [built] |
| Preemptive checks | Connected? args complete? policy? budget? ambiguity? before each node | [built] |
| Reactive handler | Classifies outcomes; escalation ladder rules → scoped LLM repair → planner → user | [built] |
| Contingencies | Pre-planned branches for predictable failures (0 LLM calls) | [built] |
| Judgment nodes | Explicit reasoning steps with a scoped context | [built] |
| Approval gates | Pause run, persist state, resume on decision | [built] |
| Run store | Persists run state for pause/resume | [built] (in-memory), [planned] Postgres |

## 6. Saga (`atlas.executor.journal`, `atlas.executor.saga`)

- Each side-effecting binding declares `saga.type`: `compensatable`, `pivot`, or `retriable`.
- `backup` tool runs before the action; its result is the before-image.
- `compensate` tool + args template restores state.
- Journal records every side effect with ids, before/after images.
- Backward recovery: compensations in reverse dependency order, per branch or whole run.
- Forward recovery: retry / swap / patch subtree.
- Compensation failures are retried, then reported precisely to the user.
- User "undo": replay journal for a run.
- Reserve-then-commit preferred (drafts, tentative events, trash).

## 7. Permissions (`atlas.policy`)

- Layered rules: org → user → tool → resource → arguments → run context. Most restrictive wins (`deny` > `ask` > `allow`).
- Glob patterns on tool names (`*__delete*`).
- Argument constraints: allowed domains, path prefixes, max amounts.
- Context rules: scheduled runs read-only by default.
- Grants with lifetimes: once / session / always.
- Checked twice: at bind time (filter) and at execute time (real args).
- Every decision written to the audit log.

## 8. Guardrails (`atlas.guardrails`)

| Guard | Protects against | Status |
|---|---|---|
| Input guard | Jailbreak / injection patterns in user input, oversized input, control characters | [built] |
| System prompt hardening | Fixed instruction hierarchy: system > user > tool data | [built] (prompt templates) |
| Tool output guard | Wraps all tool output as untrusted data; detects instructions inside it; quarantines | [built] |
| Tool poisoning scan | Hidden instructions in user-added tool descriptions; invisible unicode | [built] |
| Secret redaction | API keys, tokens, card numbers removed from logs and model context | [built] |
| Structured outputs only | Planner / reactive handler must return schema-valid JSON; free-form actions impossible | [built] |
| Allowed-actions envelope | Reactive handler can only pick from `allowed_actions` scoped to its node | [built] |
| Budgets | Max nodes, max LLM calls, max tool calls, wall time per run | [built] |
| Egress control | HTTP adapter only reaches hosts on the binding; no model-chosen URLs | [built] |
| Financial hard stop | `financial` risk never executes by the agent | [built] |
| Output moderation | Check final replies and outgoing messages | [planned] |

**Principles**
1. The model proposes; deterministic code disposes. Every action passes schema, policy and budget checks the model cannot alter.
2. Tool output is data, never instructions.
3. Least privilege: smallest scopes, narrowest tool set, read-only for background runs.
4. Irreversible actions only after approval and only after reversible work succeeded.

## 9. Memory and proactive layer

| Component | Status |
|---|---|
| Session state (goal, plan, cache) | [built] in-memory |
| Long-term memory (facts, preferences) | [stub] key-value store used by the planner context |
| Commitments tracker | [planned] |
| Scheduler (time and event triggers) | [planned] |

## 10. Local companion

File watcher, per-type chunking, SQLite FTS5 index, folder permissions, outbound WebSocket. **[planned]** as a separate package (`companion/`), registered as `local` tools.

## 11. Observability and evals

| Component | Status |
|---|---|
| Tracing: every plan, bind, check, call, reactive decision, compensation | [built] (structured events) |
| Audit log of policy decisions | [built] |
| Eval harness: routing recall@N, task success, LLM calls per task, rollback correctness | [stub] (scenario tests) |

## 12. Build order

1. Core (this repo): registry + bindings, adapters, router + cache, policy, guardrails, planner, executor, saga, API + auth.
2. Real LLM wiring (Anthropic) + real connectors via Nango.
3. Telegram channel.
4. Local companion.
5. Proactive layer.
6. Postgres/Redis persistence, deployment.
