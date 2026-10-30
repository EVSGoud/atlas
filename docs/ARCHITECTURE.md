# Architecture

Atlas is a multi-user assistant. Each user brings their own models, connects their own apps and tools, and gets requests planned as a DAG, executed with checks before and after every step, and rolled back when needed.

## Layers

```
api/        HTTP (FastAPI, versioned /v1 routers). Auth, validation, rate limits. No business logic.
services/   Use cases: assistant (chat/approve/answer/undo), planner, executor, catalog, onboarding,
            models (BYO LLM), connections, policies, auth, search (router + tool index).
domain/     Pure logic, no I/O: models, policy engine, plan validator, ${ref} resolution,
            session tool cache, saga journal, guardrails.
infra/      Adapters to the outside: database (SQLAlchemy + Alembic), tool adapters (native, HTTP, MCP),
            LLM providers, embedding providers, job queue.
workers/    Background execution (arq) for cloud mode.
container.py  The composition root: every service is built here, once, from Settings.
```

Dependencies point inward: `api → services → domain`, with `services → infra` for I/O. `domain` imports nothing from the other layers.

## Deployment modes

One codebase, chosen by `ATLAS_MODE`:

| | `local` | `cloud` |
|---|---|---|
| Database | SQLite in `~/.atlas` (folder is `0700`) | Postgres |
| Vector search | numpy, in-process | pgvector (`<=>` cosine) |
| Background jobs | asyncio tasks in the API process | arq workers via Redis |
| Secrets | generated into `~/.atlas` (`0600`) | must be provided |
| User-supplied URLs | localhost allowed (Ollama, LM Studio) | https only, private/reserved IPs blocked |
| Migrations | applied on `atlas serve` | `atlas migrate` as a release step |

## Multi-tenancy

Separation is enforced in the data layer, not by convention in routes:

- **Every user-owned table has `user_id`**, and the repositories for those tables are constructed with a user id and filter on it in every query. Fetching a row by id that belongs to someone else raises `NotFound`, the same error as a missing row.
- **Tools.** System tools have `owner_id = NULL`; a user's tools (from their MCP servers or OpenAPI specs) are visible only to them. `ToolSet` is the per-request view (system + own − disabled); it refuses to be built with another user's tools.
- **Execution.** Each run gets a `RunContext` built for one user: their ToolSet, policy engine, LLM, credentials vault, and an MCP adapter that only knows their servers. The executor reads nothing outside it. Resuming a run checks the context belongs to the run's owner.
- **Credentials.** LLM API keys and app tokens are encrypted with Fernet before storage, masked in API responses, and never placed in a prompt.
- **Sessions and runs.** A session id or run id from another user behaves like a missing one.
- **Roles.** The first account on an install is `admin`; only admins add org-wide policy rules. Users manage their own rules, which can tighten but never loosen org rules.

## Bring your own model

Each user can save model profiles with a role:

| Role | Used for | Providers |
|---|---|---|
| `main` | planning | `anthropic`, `openai`, `openai_compatible` |
| `small` | judgment, repair, tool enrichment (falls back to `main`) | same |
| `embedding` | semantic tool search | `openai`, `openai_compatible`, `voyage`, `hashing` |

`openai_compatible` covers anything speaking the Chat Completions API: Ollama, LM Studio, vLLM, llama.cpp, OpenRouter, Groq, Together, Fireworks, Azure OpenAI (use `extra_headers: {"api-key": "{api_key}"}`), Gemini's compatible endpoint and LiteLLM. Providers are implemented over plain HTTP, with no vendor SDKs.

Structured output uses a forced tool call (`structured_mode: tools`). If a server rejects tool calling, the provider retries in JSON mode automatically; set `structured_mode: json` for models that never support tools.

Resolution per role: the user's default profile → the server default from settings → (embeddings) the offline hashing embedder.

## Tool registry and semantic discovery

**Onboarding** (MCP server or OpenAPI spec), as a background job:
1. list tools → 2. scan for hidden instructions (tool poisoning) → 3. infer risk → 4. LLM enrichment (better description, when-not-to-use, example user requests, capability phrases; the output is scanned again) → 5. store → 6. build views → 7. embed.

**Views.** A tool card is too small to chunk, so each tool gets several searchable texts instead: its description, each example query, each capability phrase, and its parameters. Each view has a BM25 entry and an embedding.

**Embedding spaces.** Embeddings are stored per `provider:model`, so users can bring different embedding models; system tools are embedded lazily in a new space the first time a user of that space searches.

**Search.** BM25 ranking and vector ranking over a user's visible views, collapsed to tools by best view and merged with reciprocal rank fusion, then filtered by policy.

**Binding.** The planner names capabilities; the router binds each to a tool (an exact capability match wins, otherwise semantic search).

**Session cache.** Per session: pinned + warm (recently used, scored on recency/frequency/success with hysteresis) + fresh (router hits), within a fixed budget (`ATLAS_TOOL_BUDGET`, default 12). It decides which capabilities the planner sees, and is persisted in `sessions`.

## Planning and execution

- **Plan → bind → validate:** cycles, references, unknown tools, permissions, saga order (irreversible steps after reversible ones), approval before sends and deletes. One self-correction round.
- **Execute** in parallel waves, with `foreach` fan-out into branches.
- **Preemptive checks:** all missing app connections are requested up front, before any work; arguments, policy and budget are checked before each call.
- **Reactive ladder:** transient retry → pre-planned contingency (no LLM) → scoped repair, where the LLM chooses one action limited to its branch (retry, swap tool, patch the subtree and rejoin the plan, skip) → ask the user.
- **Sagas:** backups (before-images), a journal, rollback of rejected branches, cancel, and undo.
- **Persistence:** runs are JSON snapshots in `runs`; any API process or worker can resume them.

## Guardrails

- Input checks for jailbreak and override attempts.
- Fixed instruction hierarchy in every prompt.
- Tool output is always untrusted: redacted, fenced, and quarantined if it contains instructions.
- Tool-poisoning scan at onboarding.
- Structured outputs only, with a fixed allowed-actions envelope for repairs.
- Budgets on LLM calls, tool calls and time.
- Egress: HTTP tools call only the endpoint set at registration.
- Outbound URL checks against private networks in cloud mode.
- The agent never executes financial actions.

## Status

| Area | State |
|---|---|
| Registry, onboarding (MCP, OpenAPI), hybrid search, session cache | built, tested on SQLite and Postgres + pgvector |
| BYO LLM and embeddings, encrypted credentials | built (providers tested against mocked HTTP) |
| Planner, executor, reactive ladder, sagas, persisted runs | built, tested end to end |
| Auth (JWT, refresh rotation, revocation, lockout, devices), roles, policies, audit | built, tested |
| Background jobs | in-process tested; arq worker wired, not yet run against Redis |
| Nango-managed OAuth | token fetch implemented, not tested against a live Nango |
| Docker image / compose | written; not built in this environment |
| Next | Postgres full-text search instead of in-process BM25 at scale; planner-level replan on `escalate`; Telegram channel; local file companion; streaming run updates (SSE) |
