# Architecture

Atlas is an assistant that plans before it acts. It runs as one person's desktop app (the default) or as a multi-user server. Each user brings their own models, connects their own apps and tools, and gets requests planned as a DAG, executed with checks before and after every step, and rolled back when needed.

## Layers

```
api/        HTTP (FastAPI, versioned /v1 routers). Auth, validation, rate limits. No business logic.
services/   Use cases: assistant (chat/approve/answer/undo), planner, executor, catalog, onboarding,
            models (BYO LLM), connections, policies, auth, desktop (single-user mode),
            search (router + tool index).
domain/     Pure logic, no I/O: models, policy engine, plan validator, ${ref} resolution,
            session tool cache, saga journal, guardrails.
infra/      Adapters to the outside: database (SQLAlchemy + Alembic), tool adapters (native, HTTP, MCP),
            LLM providers, embedding providers, job queue.
library/    The local file library: extraction, models, store, search; folders.py (rules), jobs.py
            (the background indexing thread) and manager.py (what the app and tools use).
plugins/    Built-in tools that need this computer: laptop, library (local mode only).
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
| Sign-in | single-user: no accounts; a launch token or the app-lock passphrase opens a session (`ATLAS_SINGLE_USER=false` for accounts) | accounts, email verification, sessions |
| Web UI | `atlas serve` serves it at `/app/` (from the package, or the repo's `frontend/public`) | its own deployment (`frontend/`, nginx) |
| Laptop tools, file library | on by default (single-user) | refused (they would act on the server) |
| Default model | any URL, including the laptop's Ollama | a hosted API under the operator's key, or the operator's own model servers |

### Cloud deployables

```
browser ──► web (frontend/, nginx) ──/v1──► api ──► Postgres, Redis
                 static files               worker ──► Redis jobs, SMTP, model APIs
```

`web` and `api` ship as separate images and scale separately. By default `web` forwards `/v1`, `/healthz` and `/readyz` to the API. The browser then sees one origin, the refresh cookie stays first-party with `SameSite=Strict`, and no CORS is needed. nginx overwrites `X-Forwarded-For` with the client address, and the API trusts that header only from `ATLAS_FORWARDED_ALLOW_IPS`.

The web app can also call the API on its own origin (`ATLAS_API_URL` on the web image, `ATLAS_CORS_ORIGINS` on the API). Both must then be on the same site, such as `app.` and `api.` under one domain, or browsers won't send the cookie. Email links use `ATLAS_WEB_URL`; OAuth callbacks use `ATLAS_PUBLIC_BASE_URL`.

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

**Imported catalogs (ACI.dev).** `atlas catalog import-aci <aci>/backend/apps` turns ACI's integration definitions (Apache 2.0) into shared catalog cards: 968 tools across 98 apps. About 98% are declarative REST calls, so Atlas calls each vendor's API **directly** with its own HTTP adapter and the user's credentials. ACI's server isn't involved. Each card's binding carries the HTTP method, the URL template, which section (path, query, header, body) each argument goes to, hidden fixed arguments, and the app's auth scheme (API key in a header or query, or an OAuth bearer token). Its `auth_ref` is the app name, so a missing credential triggers the usual connect pause. Risk comes from the HTTP method plus name hints, and payment apps are financial (denied by default). ACI's "connector" functions (custom code inside ACI) are skipped. Imported descriptions go through the poisoning scan like any other tool.

**Registering one endpoint.** `POST /v1/tools` takes a tool contract (see [TOOL_CONTRACT.md](TOOL_CONTRACT.md)) and applies the same rules, without needing an OpenAPI spec. A tool can raise its own risk, but only an admin can lower it. When a tool's risk, arguments or endpoint change, its standing grants are dropped.

**Search.** BM25 ranking and vector ranking over a user's visible views, collapsed to tools by best view and merged with reciprocal rank fusion, then filtered by policy.

**Binding.** The planner names capabilities; the router binds each to a tool (an exact capability match wins, otherwise semantic search).

**Session cache.** Per session: pinned + warm (recently used, scored on recency/frequency/success with hysteresis) + fresh (router hits), within a fixed budget (`ATLAS_TOOL_BUDGET`, default 12). It decides which capabilities the planner sees, and is persisted in `sessions`.

## Planning and execution

- **Scope expansion:** the planner starts from the session's small menu. When it reports a gap (`missing: [{need, why}]`), or names a capability whose best tool isn't on the menu, the router searches the whole registry for each gap. The hits join the menu and the planner gets one more turn. A gap that survives becomes an `out_of_scope` run with an honest answer: the closest things Atlas can do, and any matching tools the user's policy turns off. A capability never binds to a nearest-but-unrelated tool.
- **Plan → bind → validate:** cycles, references, unknown tools, permissions, saga order (irreversible steps after reversible ones), approval before sends and deletes. One self-correction round.
- **Execute** in parallel waves, with `foreach` fan-out into branches.
- **Preemptive checks:** all missing app connections are requested up front, before any work; arguments, policy and budget are checked before each call.
- **Reactive ladder:** transient retry → pre-planned contingency (no LLM) → scoped repair, where the LLM chooses one action limited to its branch (retry, swap tool, patch the subtree and rejoin the plan, skip) → ask the user.
- **Sagas:** backups (before-images), a journal, rollback of rejected branches, cancel, and undo.
- **Outbound check:** a call that carries data from earlier steps beyond this computer pauses with its exact
  arguments. That covers HTTP and MCP tools, reads included (their arguments reach the service too), and native
  tools marked `egress`, like `laptop__open`. Reading onward within the one app that supplied the data doesn't
  ask. Arguments rewritten by repair count as earlier data. Files, emails and web pages can hide instructions
  that the output guard's patterns miss; this is the backstop that doesn't depend on spotting them. The user can
  allow it once, allow that tool for the chat, or skip that call. `ATLAS_CONFIRM_OUTBOUND=false` turns it off.
- **Approvals cover exact calls:** an approval step lists the real calls after it, whatever the plan chose to
  show, and stores a fingerprint of each (tool + arguments). A call that wasn't listed, or whose arguments
  differ when it runs, gets its own approval. A tool that policy marks "ask" works the same way.
- **Unknown tools:** a tool's risk is guessed from what it says about itself. Only a name starting with a
  reading verb counts as a read; an unrecognised MCP tool counts as `send`, so it asks first.
- **Persistence:** runs are JSON snapshots in `runs`; any API process or worker can resume them.
- **Live updates:** `GET /v1/runs/{id}/events` and `GET /v1/library/events` are server-sent events. A
  run's stream wakes as soon as this process saves the run (`core/changes.py`), and otherwise rechecks
  every 2 s, which catches cloud workers. Streams end after 5 minutes and the client reconnects, so an
  ended session also stops its streams.

## Conversations, audit and encryption

**A chat** is a `sessions` row, and its turns are its runs, so nothing is stored twice. The app lists chats and shows them again from `/v1/conversations`.

**Context.** The planner gets a rolling summary plus the last 6 turns. At 10 unsummarised turns, the older ones fold into the summary with one small model call, which isn't charged to the run. If that call fails or its output looks like instructions, the old summary stays and older turns just drop out of context.

**Recalled text is untrusted.** Earlier replies carry text from files and emails, so everything recalled is redacted, stripped of hidden characters, size-limited and fenced, and a turn that reads like instructions is left out. The planner used to see no tool output at all, so a plan made with history in view is marked: a value in it that the user didn't say in this message counts as outside data, and the outbound check applies to it.

**Audit.** `audit_events` is append-only and records each message and guard verdict, plan, tool call with arguments and result, approval, answer, reply and refusal. Events are saved with the run, so they survive a crash up to the last save, and a side effect is logged before it starts. Secrets are redacted, and arguments and results are cut at 8,000 characters. Rows stay after a chat is deleted. Prompts sent to models aren't recorded.

**Encryption at rest.** `SealedText` and `SealedJSON` columns are encrypted with `ATLAS_ENCRYPTION_KEY` (Fernet): run requests and snapshots, chat titles and summaries, memories, audit details and policy reasons. Credentials were already encrypted. Ids, statuses, timestamps, event and tool names stay readable, because they're what queries filter on. Rows from before this are encrypted at startup. Without the key this data can't be read, and it shows as a placeholder rather than stopping the app. `library.db` isn't covered yet.

## Durable runs

A run is one JSON document (`runs.snapshot`), and only the job working on it writes to it. It's saved after each wave of steps, after every call with side effects, and at each undo.

- **Before a side effect:** a call that isn't safe to repeat (not a read, not idempotent) is written to `inflight` before it starts, and cleared once it's finished and saved.
- **Heartbeat:** a running job touches `updated_at` every 30 seconds. No heartbeat for 2 minutes means the worker is gone.
- **The sweep:** local mode sweeps at startup and every minute, cloud workers every minute. Exactly one sweep takes each abandoned run (a conditional update).
- **Picking a run up:** nothing planned yet: plan again. A question still open: back to waiting. Otherwise it continues from the last save: finished steps stay finished, reads run again, and anything left in `inflight` comes back to the user, whatever they approved before. After 3 restarts the run fails.
- **Queue redelivery:** a job arq delivers a second time does nothing, and `start` only proceeds from `queued`. The sweep owns recovery, so a run has one path back.
- **Paused runs expire:** 24 hours for approvals, 7 days for questions and sign-ins (`ATLAS_APPROVAL_TTL_S`, `ATLAS_QUESTION_TTL_S`). Changes already made stay in place, and Undo stays available.

Other limits: `ATLAS_RUN_TIMEOUT_S` is working time across the whole run, not counting pauses. A run makes at most 5 calls at once, and one write at a time per app. A patch can't be patched and adds at most 3 steps.

A timed-out call that isn't safe to repeat is never retried: it comes back to the user. Only `429` retries, because it says the call didn't happen.

When a run finishes, one more LLM call writes the answer from the results (fenced as untrusted data). If that fails, the summary of what changed stands alone.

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

## The desktop app (single-user local mode)

One person's app on their own computer. The account system stays (sessions, cookies, device tokens all work as
in cloud mode); only the way in differs:

- **Owner.** One built-in admin account owns everything. A local database from before keeps its oldest admin.
- **Launch token.** Each `atlas serve` makes a random one-time token and writes it, with the URL, to
  `<data_dir>/launch.json` (0600). The desktop shell or `atlas open` puts it in the URL `#fragment`; the page
  swaps it for a normal session (httpOnly refresh cookie + in-memory access token) and the next token is written.
  Websites in the browser can't read the file, so they can't open a session.
- **App lock.** Optional passphrase (scrypt, 5-attempt lockout). With one set, opening needs the passphrase,
  sessions end after `ATLAS_APP_LOCK_IDLE_S` unused (`auth_sessions.idle_s`), and the page locks itself when idle.
- **This computer only.** Every website in the browser can send requests to 127.0.0.1, so in local mode the
  server refuses a `Host` that isn't loopback (DNS rebinding) and an `Origin` that isn't its own page, and
  `atlas serve` refuses to listen on a network address. Sign-up, password and email routes answer 404.
- **First run.** `GET /v1/setup` reports what's missing (a model, library folders); the web app's setup screen
  finds local model servers (or pulls `qwen2.5:7b` into Ollama) and picks folders with estimates, including
  the one-time model download those kinds of file need.
- **Keys.** The JWT signing key and the Fernet key for saved credentials are kept in the OS keychain
  (Windows Credential Manager, macOS Keychain, Secret Service). A copy of the data folder alone can't
  decrypt them. `<name>.keychain` marker files name the entries. While a marker exists, a missing entry is
  an error: Atlas never quietly makes a new key that can't read the old data. Without a usable keychain
  (some headless Linux), the keys stay 0600 files in the data folder. The app lock guards the UI, not these
  keys.
- **Backup.** `atlas backup` zips atlas.db and library.db (SQLite's backup API, so this works while Atlas
  runs) plus library.json. `--with-keys` adds both keys, encrypted with a passphrase (scrypt + Fernet),
  for restoring on another computer. `atlas restore` refuses a non-empty data folder unless `--force`.

### Background indexing

```
Library screen / setup ──► LibraryManager ──► library.json (folders, rules, preferences, scan state)
                               │
                               ├─► IndexProcess ══ queues ══► child process, below-normal priority
                               │      (restarts it after a crash)    IndexRunner (the only writer of library.db)
                               │                                     plan → batches → prune
                               ├─► watchdog observer ──► touch(path) (debounced, between scans)
                               └─► Library (query models + library.db, read-only use) ◄── library__search tool
```

- **Why a process.** Indexing runs torch, OCR, Whisper and Florence-2. In the API's process those would
  compete with requests for the GIL, and a native crash would take the app down. The child gets folder
  and preference changes as a `reload` message (it re-reads library.json, which only the app writes) and
  sends back progress and scan state. Both open library.db, which is SQLite in WAL mode: the child writes
  and search reads. The cost is that the text and image models load in both processes when both search
  and indexing run (about 2 GB more GPU memory). `ATLAS_LIBRARY_PROCESS=false` runs the runner as a thread.

- **Plan.** Walk each folder with its rules (kinds, exclude globs, size cap, newest-N cap) and order the work
  documents → photos → audio → video, newest first, so the most useful files are searchable soonest. Files
  whose size and mtime match the index are skipped without hashing.
- **Run.** Batches of `batch_size`. Every file commits in its own transaction, so pausing, quitting or a crash
  loses at most the file in progress, and `scan_pending` in library.json makes the next start carry on.
  Between files the runner honours pause and cancel, waits while on battery (if asked), and in gentle mode
  rests as long as the last file took.
- **Prune** only after a complete pass: records of files that are gone or no longer included are removed.

## Accounts and sign-in

All accounts live in the server's database (Postgres in the cloud). A desktop app signs in to the same accounts; only things that must stay on the laptop (the file index) are local.

- **Sign-up.** In cloud mode new accounts confirm their email first. Sign-up and "forgot password" answer the same whether or not the email has an account, and unknown emails take as long to reject as wrong passwords, so neither reveals who has an account. The first admin is made with `atlas create-admin` (in local mode the first sign-up is admin).
- **Sessions.** Each sign-in is a row in `auth_sessions`. The 15-minute access token carries the session id, and every request checks the session is still open, so ending a session (sign out, "sign out everywhere", removing it from the Account page, a password change or reset) stops its tokens at once. Sessions renew for 30 days of inactivity and end after 90 days regardless.
- **Refresh tokens** are stored as hashes and work once. Using one that was already spent ends the session: a copied token is useless as soon as either party uses it. A 20-second grace covers two browser tabs refreshing together.
- **Browsers vs apps.** The web UI keeps the access token in memory and the refresh token in an httpOnly, SameSite=Strict cookie limited to `/v1/auth`, which page scripts can't read. Apps (desktop, CLI) get the refresh token in the body and keep it in the OS keychain. Device tokens (`dev_…`) can chat and use local files but can't manage the account.
- **Email** goes through the worker, encrypted in the queue, over SMTP: any provider in production, Mailpit locally.
- **Rate limits** live in Redis in cloud mode, shared by every API replica: sign-in, sign-up and reset are limited per client IP, chat and tool calls per user. The account lockout (5 wrong passwords, 5 minutes) is in the database.
- **Key rotation.** Put the old signing key in `ATLAS_PREVIOUS_SECRET_KEYS`; tokens it signed keep working until they expire.

## Status

| Area | State |
|---|---|
| Registry, onboarding (MCP, OpenAPI), hybrid search, session cache | built, tested on SQLite and Postgres + pgvector |
| BYO LLM and embeddings, encrypted credentials | built (providers tested against mocked HTTP) |
| Planner, executor, reactive ladder, sagas, persisted runs | built, tested end to end |
| Accounts: sessions, refresh-reuse detection, email verification, password reset, browser cookie, devices, key rotation, shared rate limits | built; tested on SQLite and Postgres, and end to end against the compose stack (`deploy/smoke.py`) |
| Human-in-the-loop pauses (approval, question, connect) | built; resuming after a process restart tested |
| Outbound check (per-call approval for writes leaving the computer with earlier data) | built, unit tested; shown in the chat screen |
| Desktop keys in the OS keychain, backup/restore | built, unit tested (keychain faked in tests); used for real on Windows |
| Indexing in its own process | built; crash-restart tested with a stand-in engine, real models run by hand |
| User vault + OAuth sign-in during a run | built: PKCE, single-use state, signed connect links, automatic resume, silent refresh, reconnect on 401, API-key form with expiry; tested against a real in-process OAuth server. Not yet tested against Google/GitHub (needs registered OAuth clients) |
| LLM onboarding | presets (hosted, cloud, gateway, local), local discovery, model lists, quick setup, OpenRouter sign-in; tested over real loopback HTTP |
| Tool quality | full-schema argument checks with fix-it messages and safe coercion; output shaping (noise removed, lists cut with a paging hint); discovery benchmark (968 tools: hashing hit@12 0.83, local bge hit@12 0.88); LLM enrichment command (not yet run: needs an LLM key) |
| Laptop control plugin (`atlas.plugins.laptop`) | built; file tools tested, OS tools run by hand on Windows |
| Local multimodal library (`atlas.library`, `atlas.plugins.library`) | built: PDFs (pypdfium2 + pdfplumber), images, text, docx/pptx/xlsx, audio, video; SQLite + FTS5 + sqlite-vec; 23 end-to-end tests with real models on CUDA (`pytest -m models`, ~130 s on an RTX 4070). Folders, rules, background batched job with pause/resume/cancel, power and gentle modes: unit-tested with a stand-in engine, and run for real from the web app. Next: OCR on the GPU (onnxruntime-gpu), legacy .doc/.xls/.ppt, encryption at rest (SQLCipher) |
| Desktop mode | built: no accounts, one-time launch token, app lock, loopback Host/Origin checks, first-run setup; API-tested, and driven in Edge end to end (launch, setup, indexing, lock, unlock) |
| Web app | plain ES modules (`frontend/public/js`: core, auth, folders, one module per screen), strict CSP, fonts served locally |
| Background jobs | in-process tested; arq worker runs runs and emails through real Redis in the compose stack |
| Nango-managed OAuth | token fetch implemented, not tested against a live Nango |
| Docker image / compose | built and run: Postgres + pgvector, Redis, Mailpit, migrate, API, worker, all healthy; CI boots it and runs the smoke test |
| Next | desktop shell (Tauri) and installers; encrypting stored keys with the app-lock passphrase; Postgres full-text search instead of in-process BM25 at scale; planner-level replan on `escalate`; streaming run updates (SSE) |
