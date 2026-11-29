# Entry points: API, command line, worker

Where requests come in. Generated from the code by `docs/code-map/build.py`: edit the code's docstrings, or `docs/code-map/guide.json`, not this page.

[All reference pages](README.md) · [Code map](../code-map/index.html)

## atlas/

The backend package. Start with container.py (how it's wired) and services/assistant.py (what a chat does).

| File | What it's for |
|---|---|
| [cli.py](#atlas-cli) | `atlas` command line. |

<a id="atlas-cli"></a>

### cli

[`backend/src/atlas/cli.py`](../../backend/src/atlas/cli.py) · 331 lines

> `atlas` command line.
>
> atlas serve [--open]   run the API (local mode applies migrations automatically; --open opens the app)
> atlas open             open the running local app in the browser
> atlas migrate          apply database migrations (cloud deployments run this once per release)
> atlas worker           run a background worker (cloud mode)
> atlas create-admin     create an account from the terminal
> atlas backup [PATH] [--with-keys]   back up the local data folder to a zip (see services/backup.py)
> atlas restore PATH     restore a backup into ATLAS_DATA_DIR (stop Atlas first)
> atlas library index    index ATLAS_LIBRARY_ROOTS (or --root) into the local library
> atlas library search   search the library;  atlas library watch: keep it current
> atlas catalog import-aci PATH   import ACI.dev integrations (REST functions) into the shared catalog

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`alembic_config`](../../backend/src/atlas/cli.py#L24) | `(url) → Any` | The Alembic configuration for the migrations, pointed at a database URL. |
| [`migrate`](../../backend/src/atlas/cli.py#L34) | `(url) → None` | Bring the database schema up to date (`atlas migrate`). |
| [`serve`](../../backend/src/atlas/cli.py#L40) | `(host, port, open_browser) → None` | Run Atlas: the API and, on the desktop, the web app (`atlas serve`); optionally open the browser. |
| [`open_app`](../../backend/src/atlas/cli.py#L84) | `() → None` | Open the running desktop app in the browser (`atlas open`). |
| [`library`](../../backend/src/atlas/cli.py#L106) | `(args) → None` | The `atlas library` commands: index folders, search, watch, and show stats. |
| [`backup_or_restore`](../../backend/src/atlas/cli.py#L141) | `(args) → None` | `atlas backup` and `atlas restore`: save the data folder to a zip, or bring one back. |
| [`main`](../../backend/src/atlas/cli.py#L259) | `(argv) → None` | The `atlas` command line: parses the command and runs it. |

<details><summary>5 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_open_when_ready`](../../backend/src/atlas/cli.py#L66) | `(health, url) → None` | Opens the browser once the server answers (url() is read then: the token may have rotated). |
| [`_create_admin`](../../backend/src/atlas/cli.py#L97) (async) | `(email, password) → None` | Creates (or promotes) a verified admin. In cloud mode this is how the first admin is made. |
| [`_import_aci`](../../backend/src/atlas/cli.py#L180) (async) | `(apps_dir, only) → None` | – |
| [`_benchmark`](../../backend/src/atlas/cli.py#L208) (async) | `(cases, embedder, model) → None` | – |
| [`_enrich`](../../backend/src/atlas/cli.py#L225) (async) | `(only, limit) → None` | LLM-written descriptions, example requests and when-not-to-use for imported catalog tools. |

</details>

Uses: [api.app](entry-points.md#atlas-api-app), [container](core.md#atlas-container), [core.config](core.md#atlas-core-config), [core.logging](core.md#atlas-core-logging), [infra.db.repositories](infra.md#atlas-infra-db-repositories), [infra.embeddings.providers](infra.md#atlas-infra-embeddings-providers), [infra.llm.providers](infra.md#atlas-infra-llm-providers), [integrations](integrations-and-plugins.md#atlas-integrations), [library](library.md#atlas-library), [services](services.md#atlas-services), [services.desktop](services.md#atlas-services-desktop), [services.onboarding](services.md#atlas-services-onboarding), [workers.arq_worker](entry-points.md#atlas-workers-arqworker)

## atlas/api/

The HTTP layer (FastAPI). app.py builds the app and its security headers; deps.py gives routes the signed-in person, their scopes, the database session and rate limits; streams.py sends live updates as server-sent events.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-api) | – |
| [app.py](#atlas-api-app) | HTTP API factory. Every /v1 route except register/login/refresh needs a bearer token, and the user id always comes from the token, never from the request. |
| [deps.py](#atlas-api-deps) | FastAPI dependencies: container, authenticated principal, scopes, rate limits. |
| [streams.py](#atlas-api-streams) | Live updates as server-sent events: the web app follows runs and the library job without polling. |

<a id="atlas-api"></a>

### api

[`backend/src/atlas/api/__init__.py`](../../backend/src/atlas/api/__init__.py) · 1 lines

<a id="atlas-api-app"></a>

### api.app

[`backend/src/atlas/api/app.py`](../../backend/src/atlas/api/app.py) · 145 lines

> HTTP API factory. Every /v1 route except register/login/refresh needs a bearer token,
> and the user id always comes from the token, never from the request.
>
> In local mode the server is reachable from every website open in the browser (they can all send requests
> to 127.0.0.1), so it also refuses requests whose Host isn't this computer (DNS rebinding) and requests from
> other sites' pages (Origin), on top of needing a token.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`create_app`](../../backend/src/atlas/api/app.py#L41) | `(c, *, limiter, run_startup) → FastAPI` | Build the FastAPI app around a container: security headers, error handling, the /v1 routes, the web app at /app on the desktop, and the startup and shutdown of the container and the run sweeper. |

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_hostname`](../../backend/src/atlas/api/app.py#L37) | `(value) → str` | – |
| [`_refuse`](../../backend/src/atlas/api/app.py#L143) | `(status, code, message) → JSONResponse` | – |

</details>

Constants: `LOOPBACK`, `WEB_CSP`

Uses: [api.deps](entry-points.md#atlas-api-deps), [api.v1](entry-points.md#atlas-api-v1), [container](core.md#atlas-container), [core.errors](core.md#atlas-core-errors), [core.logging](core.md#atlas-core-logging), [infra.queue.jobs](infra.md#atlas-infra-queue-jobs), [infra.ratelimit](infra.md#atlas-infra-ratelimit)

Used by: [cli](entry-points.md#atlas-cli)

<a id="atlas-api-deps"></a>

### api.deps

[`backend/src/atlas/api/deps.py`](../../backend/src/atlas/api/deps.py) · 87 lines

> FastAPI dependencies: container, authenticated principal, scopes, rate limits.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`container`](../../backend/src/atlas/api/deps.py#L20) | `(request) → Container` | The app's container, for routes that need its services. |
| [`db`](../../backend/src/atlas/api/deps.py#L25) (async) | `(c) → AsyncIterator[AsyncSession]` | A database session for one request. Used through DB, which commits it before the response is sent. |
| [`principal`](../../backend/src/atlas/api/deps.py#L37) (async) | `(creds, c) → Principal` | The signed-in caller, from the bearer token. Raises Unauthorized without a valid one. |
| [`signed_in`](../../backend/src/atlas/api/deps.py#L46) (async) | `(p) → Principal` | Account management needs a real sign-in; a device token can't sign others out or mint more tokens. |
| [`accounts`](../../backend/src/atlas/api/deps.py#L53) | `(c) → None` | Sign-up, passwords and email links exist only where there are accounts (not in single-user mode). |
| [`desktop`](../../backend/src/atlas/api/deps.py#L59) | `(c) → DesktopService` | The desktop (single-user) service; NotFound when Atlas runs with accounts. |
| [`scoped`](../../backend/src/atlas/api/deps.py#L66) | `(scope) → Callable[..., Principal]` | A dependency that gives the signed-in caller only if their token carries `scope`. |
| [`limiter`](../../backend/src/atlas/api/deps.py#L74) | `(request) → RateLimiter` | The app's rate limiter. |
| [`client_ip`](../../backend/src/atlas/api/deps.py#L79) | `(request) → str` | The caller's address. Behind a load balancer this is right only when uvicorn trusts the proxy's X-Forwarded-For (ATLAS_FORWARDED_ALLOW_IPS). |

Constants: `DB`

Uses: [container](core.md#atlas-container), [core.errors](core.md#atlas-core-errors), [domain.models](domain.md#atlas-domain-models), [infra.ratelimit](infra.md#atlas-infra-ratelimit), [services.auth](services.md#atlas-services-auth), [services.desktop](services.md#atlas-services-desktop)

Used by: [api.app](entry-points.md#atlas-api-app), [api.v1.auth](entry-points.md#atlas-api-v1-auth), [api.v1.chat](entry-points.md#atlas-api-v1-chat), [api.v1.connections](entry-points.md#atlas-api-v1-connections), [api.v1.conversations](entry-points.md#atlas-api-v1-conversations), [api.v1.library](entry-points.md#atlas-api-v1-library), [api.v1.models](entry-points.md#atlas-api-v1-models), [api.v1.policies](entry-points.md#atlas-api-v1-policies), [api.v1.preferences](entry-points.md#atlas-api-v1-preferences), [api.v1.setup](entry-points.md#atlas-api-v1-setup), [api.v1.tools](entry-points.md#atlas-api-v1-tools), [api.v1.vault](entry-points.md#atlas-api-v1-vault)

<a id="atlas-api-streams"></a>

### api.streams

[`backend/src/atlas/api/streams.py`](../../backend/src/atlas/api/streams.py) · 34 lines

> Live updates as server-sent events: the web app follows runs and the library job without polling.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`event_stream`](../../backend/src/atlas/api/streams.py#L15) | `(request, read, wait, finished) → StreamingResponse` | Sends `read()` whenever it changes (after each `wait()`), until `finished` or STREAM_S. |

Constants: `STREAM_S`

Used by: [api.v1.chat](entry-points.md#atlas-api-v1-chat), [api.v1.library](entry-points.md#atlas-api-v1-library)

## atlas/api/v1/

One file per area of the REST API. Routes only read the request, check scopes, call a service and shape the answer. Business rules live in services.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-api-v1) | – |
| [auth.py](#atlas-api-v1-auth) | Accounts and sign-in. |
| [chat.py](#atlas-api-v1-chat) | Chat and runs. Runs execute in the background: POST /chat returns at once with a run id (status queued); follow it with GET /runs/{id}/events (server-sent events) or poll GET /runs/{id}. Pass ?wait=true to block until the run pauses or ends (handy locally and in tests; ignored by the cloud queue). |
| [connections.py](#atlas-api-v1-connections) | The user's app connections (tokens they paste, or Nango-managed OAuth). |
| [conversations.py](#atlas-api-v1-conversations) | Chats, so the app can list them and show them again, and the audit trail of what happened in them. |
| [library.py](#atlas-api-v1-library) | The local file library: folders, indexing preferences and the background job (local mode, owner only). |
| [models.py](#atlas-api-v1-models) | Bring-your-own LLM and embedding profiles, plus the onboarding helpers: |
| [policies.py](#atlas-api-v1-policies) | The caller's own permission rules, plus their audit log. Org rules are admin-only. |
| [preferences.py](#atlas-api-v1-preferences) | The caller's speed and cost settings (tools per request, tool descriptions, model tokens per request). |
| [setup.py](#atlas-api-v1-setup) | First-run setup: what's done (a model, library folders) and whether the person finished the wizard. |
| [tools.py](#atlas-api-v1-tools) | Tool catalog for the caller: list, search, enable/disable, register one endpoint, add MCP servers and OpenAPI specs. |
| [vault.py](#atlas-api-v1-vault) | The user's vault (credentials per app) and the connect flow a paused run links to. |

<a id="atlas-api-v1"></a>

### api.v1

[`backend/src/atlas/api/v1/__init__.py`](../../backend/src/atlas/api/v1/__init__.py) · 1 lines

Used by: [api.app](entry-points.md#atlas-api-app)

<a id="atlas-api-v1-auth"></a>

### api.v1.auth

[`backend/src/atlas/api/v1/auth.py`](../../backend/src/atlas/api/v1/auth.py) · 280 lines

> Accounts and sign-in.
>
> Two kinds of client:
> - the browser UI sends `X-Atlas-Client: web`. Its refresh token lives in an httpOnly, SameSite=Strict
>   cookie scoped to /v1/auth, so page scripts never see it; the access token stays in memory.
>   The custom header doubles as CSRF protection: other sites can't send it without a CORS preflight.
> - apps (desktop, CLI, mobile) get the refresh token in the response body and keep it in the OS keychain.
>
> Single-user (desktop) mode has no sign-up or passwords: /auth/desktop/open swaps the launch token (or the
> app-lock passphrase) for the same kind of session. The account routes below answer 404 there.

#### class `Credentials(BaseModel)`

#### class `EmailBody(BaseModel)`

#### class `TokenBody(BaseModel)`

#### class `ResetBody(BaseModel)`

#### class `PasswordChange(BaseModel)`

#### class `RefreshBody(BaseModel)`

#### class `LogoutAllBody(BaseModel)`

#### class `OpenBody(BaseModel)`

#### class `LockBody(BaseModel)`

#### class `DeviceBody(BaseModel)`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`is_web`](../../backend/src/atlas/api/v1/auth.py#L78) | `(request) → bool` | Whether the request comes from the web app (it then gets its refresh token as an httpOnly cookie). |
| [`register`](../../backend/src/atlas/api/v1/auth.py#L109) (async) · `post('/register', status_code=201, dependencies=ACCOUNTS)` | `(body, request, s, c, rl) → dict[str, Any]` | POST /v1/auth/register: create an account and send the email confirmation link. |
| [`verify_email`](../../backend/src/atlas/api/v1/auth.py#L117) (async) · `post('/verify-email', dependencies=ACCOUNTS)` | `(body, request, s, c, rl) → dict[str, Any]` | POST /v1/auth/verify-email: confirm an email address with the token from the link. |
| [`resend_verification`](../../backend/src/atlas/api/v1/auth.py#L125) (async) · `post('/verify-email/resend', status_code=202, dependencies=ACCOUNTS)` | `(body, request, s, c, rl) → dict[str, str]` | POST /v1/auth/verify-email/resend: send a new confirmation link, without saying whether the account exists. |
| [`forgot_password`](../../backend/src/atlas/api/v1/auth.py#L134) (async) · `post('/password/forgot', status_code=202, dependencies=ACCOUNTS)` | `(body, request, s, c, rl) → dict[str, str]` | POST /v1/auth/password/forgot: send a password reset link, without saying whether the account exists. |
| [`reset_password`](../../backend/src/atlas/api/v1/auth.py#L143) (async) · `post('/password/reset', dependencies=ACCOUNTS)` | `(body, request, s, c, rl) → dict[str, Any]` | POST /v1/auth/password/reset: set a new password with the token from the reset link. |
| [`login`](../../backend/src/atlas/api/v1/auth.py#L152) (async) · `post('/login', dependencies=ACCOUNTS)` | `(body, request, response, s, c, rl) → dict[str, Any]` | POST /v1/auth/login: sign in with email and password; returns an access token, and a refresh token (a cookie for the web app). |
| [`refresh`](../../backend/src/atlas/api/v1/auth.py#L163) (async) · `post('/refresh', response_model=None)` | `(request, response, body, s, c) → dict[str, Any] \| JSONResponse` | POST /v1/auth/refresh: swap a refresh token for a new access token. Each refresh token works once. |
| [`logout`](../../backend/src/atlas/api/v1/auth.py#L180) (async) · `post('/logout')` | `(request, response, body, creds, s, c) → dict[str, str]` | POST /v1/auth/logout: end this session. |
| [`logout_all`](../../backend/src/atlas/api/v1/auth.py#L192) (async) · `post('/logout-all')` | `(request, response, body, p, s, c) → dict[str, Any]` | POST /v1/auth/logout-all: end every session of this account, optionally keeping the current one. |
| [`desktop_status`](../../backend/src/atlas/api/v1/auth.py#L205) (async) · `get('/desktop')` | `(s, c) → dict[str, Any]` | Which sign-in this server uses: accounts, or the desktop launch token / app lock. |
| [`desktop_open`](../../backend/src/atlas/api/v1/auth.py#L211) (async) · `post('/desktop/open')` | `(body, request, response, s, c, d, rl) → dict[str, Any]` | POST /v1/auth/desktop/open: open the desktop app with its one-time launch token, or the app lock passphrase. |
| [`desktop_lock`](../../backend/src/atlas/api/v1/auth.py#L222) (async) · `put('/desktop/lock')` | `(body, request, p, s, d, rl) → dict[str, Any]` | PUT /v1/auth/desktop/lock: turn the desktop app's passphrase lock on, change it, or turn it off. |
| [`me`](../../backend/src/atlas/api/v1/auth.py#L232) (async) · `get('/me')` | `(p, s, c) → dict[str, Any]` | GET /v1/auth/me: who's signed in, and with which scopes. |
| [`change_password`](../../backend/src/atlas/api/v1/auth.py#L239) (async) · `post('/password', dependencies=ACCOUNTS)` | `(body, request, p, s, c, rl) → dict[str, Any]` | POST /v1/auth/password: change the password, given the current one. |
| [`sessions`](../../backend/src/atlas/api/v1/auth.py#L248) (async) · `get('/sessions')` | `(p, s, c) → list[dict[str, Any]]` | GET /v1/auth/sessions: where this account is signed in. |
| [`end_session`](../../backend/src/atlas/api/v1/auth.py#L255) (async) · `delete('/sessions/{session_id}', status_code=204)` | `(session_id, p, s, c) → None` | DELETE /v1/auth/sessions/{id}: sign one of those sessions out. |
| [`device`](../../backend/src/atlas/api/v1/auth.py#L262) (async) · `post('/devices', status_code=201)` | `(body, p, s, c) → dict[str, str]` | POST /v1/auth/devices: issue a long-lived token for a device or script, with limited scopes. |
| [`devices`](../../backend/src/atlas/api/v1/auth.py#L269) (async) · `get('/devices')` | `(p, s, c) → list[dict[str, Any]]` | GET /v1/auth/devices: the device tokens this account has issued. |
| [`revoke_device`](../../backend/src/atlas/api/v1/auth.py#L276) (async) · `delete('/devices/{device_id}', status_code=204)` | `(device_id, p, s, c) → None` | DELETE /v1/auth/devices/{id}: revoke a device token. |

<details><summary>5 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_ua`](../../backend/src/atlas/api/v1/auth.py#L83) | `(request) → str` | – |
| [`_set_cookie`](../../backend/src/atlas/api/v1/auth.py#L87) | `(response, c, token) → None` | – |
| [`_clear_cookie`](../../backend/src/atlas/api/v1/auth.py#L92) | `(response, c) → None` | – |
| [`_tokens_out`](../../backend/src/atlas/api/v1/auth.py#L97) | `(request, response, c, out) → dict[str, Any]` | – |
| [`_limit`](../../backend/src/atlas/api/v1/auth.py#L103) (async) | `(request, rl) → None` | – |

</details>

Constants: `ACCOUNTS`, `COOKIE`, `COOKIE_PATH`

Uses: [api.deps](entry-points.md#atlas-api-deps), [container](core.md#atlas-container), [core.errors](core.md#atlas-core-errors), [domain.models](domain.md#atlas-domain-models), [services.desktop](services.md#atlas-services-desktop)

<a id="atlas-api-v1-chat"></a>

### api.v1.chat

[`backend/src/atlas/api/v1/chat.py`](../../backend/src/atlas/api/v1/chat.py) · 120 lines

> Chat and runs. Runs execute in the background: POST /chat returns at once with a run id
> (status queued); follow it with GET /runs/{id}/events (server-sent events) or poll GET /runs/{id}.
> Pass ?wait=true to block until the run pauses or ends (handy locally and in tests; ignored by the
> cloud queue).

#### class `ChatBody(BaseModel)`

#### class `ApproveBody(BaseModel)`

#### class `AnswerBody(BaseModel)`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`chat`](../../backend/src/atlas/api/v1/chat.py#L40) (async) · `post('/chat')` | `(body, wait, p, c, rl) → dict[str, Any]` | POST /v1/chat: send a message. The run starts in the background; the answer is its id and status at once. |
| [`list_runs`](../../backend/src/atlas/api/v1/chat.py#L48) (async) · `get('/runs')` | `(p, s, c) → list[dict[str, Any]]` | GET /v1/runs: every request this person has sent, newest first. |
| [`get_run`](../../backend/src/atlas/api/v1/chat.py#L55) (async) · `get('/runs/{run_id}')` | `(run_id, p, c) → dict[str, Any]` | GET /v1/runs/{id}: one run: its plan, the state of each step, what it's waiting for, and the reply. |
| [`run_events`](../../backend/src/atlas/api/v1/chat.py#L64) (async) · `get('/runs/{run_id}/events')` | `(run_id, request, p, c) → StreamingResponse` | The run (and its trace) now and after every change, until it's settled. A run waiting for an app sign-in keeps streaming, because it resumes by itself. |
| [`get_flow`](../../backend/src/atlas/api/v1/chat.py#L81) (async) · `get('/runs/{run_id}/flow')` | `(run_id, p, s) → dict[str, Any]` | The run as a graph: its steps, what passed between them, and each step's arguments, result and decisions. |
| [`get_trace`](../../backend/src/atlas/api/v1/chat.py#L87) (async) · `get('/runs/{run_id}/trace')` | `(run_id, p, c) → list[dict[str, Any]]` | GET /v1/runs/{id}/trace: the run's event log, step by step. |
| [`approve`](../../backend/src/atlas/api/v1/chat.py#L94) (async) · `post('/runs/{run_id}/approve')` | `(run_id, body, wait, p, c) → dict[str, Any]` | POST /v1/runs/{id}/approve: approve (or reject, per step or item) what a paused run is waiting to do. |
| [`answer`](../../backend/src/atlas/api/v1/chat.py#L101) (async) · `post('/runs/{run_id}/answer')` | `(run_id, body, wait, p, c) → dict[str, Any]` | POST /v1/runs/{id}/answer: answer a run's question (Atlas's, or a tool's), or say an app is connected. |
| [`stop`](../../backend/src/atlas/api/v1/chat.py#L108) (async) · `post('/runs/{run_id}/stop')` | `(run_id, wait, p, c) → dict[str, Any]` | Stop a request that's waiting on you (an approval, a question, a sign-in); what it changed is undone where it can be. It frees the chat for a new request. |
| [`undo`](../../backend/src/atlas/api/v1/chat.py#L116) (async) · `post('/runs/{run_id}/undo')` | `(run_id, wait, p, c) → dict[str, Any]` | POST /v1/runs/{id}/undo: undo what a finished run changed, where the tools can. |

Constants: `SETTLED`

Uses: [api.deps](entry-points.md#atlas-api-deps), [api.streams](entry-points.md#atlas-api-streams), [container](core.md#atlas-container), [domain.models](domain.md#atlas-domain-models), [services.flow](services.md#atlas-services-flow)

<a id="atlas-api-v1-connections"></a>

### api.v1.connections

[`backend/src/atlas/api/v1/connections.py`](../../backend/src/atlas/api/v1/connections.py) · 46 lines

> The user's app connections (tokens they paste, or Nango-managed OAuth).

#### class `ConnectBody(BaseModel)`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`list_connections`](../../backend/src/atlas/api/v1/connections.py#L22) (async) · `get('')` | `(p, s, c) → list[dict[str, Any]]` | GET /v1/connections: the apps this person has connected. |
| [`connect`](../../backend/src/atlas/api/v1/connections.py#L29) (async) · `put('/{auth_ref}')` | `(auth_ref, body, p, s, c) → dict[str, str]` | PUT /v1/connections/{app}: connect an app with a token, or a Nango connection id. |
| [`disconnect`](../../backend/src/atlas/api/v1/connections.py#L42) (async) · `delete('/{auth_ref}', status_code=204)` | `(auth_ref, p, s, c) → None` | DELETE /v1/connections/{app}: remove an app's connection. |

Uses: [api.deps](entry-points.md#atlas-api-deps), [container](core.md#atlas-container), [core.errors](core.md#atlas-core-errors), [domain.models](domain.md#atlas-domain-models)

<a id="atlas-api-v1-conversations"></a>

### api.v1.conversations

[`backend/src/atlas/api/v1/conversations.py`](../../backend/src/atlas/api/v1/conversations.py) · 42 lines

> Chats, so the app can list them and show them again, and the audit trail of what happened in them.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`list_conversations`](../../backend/src/atlas/api/v1/conversations.py#L15) (async) · `get('/conversations')` | `(p, s, c) → list[dict[str, Any]]` | GET /v1/conversations: this person's chats, newest first. |
| [`get_conversation`](../../backend/src/atlas/api/v1/conversations.py#L22) (async) · `get('/conversations/{session_id}')` | `(session_id, p, c, s) → dict[str, Any]` | GET /v1/conversations/{id}: one chat and its latest runs. |
| [`delete_conversation`](../../backend/src/atlas/api/v1/conversations.py#L30) (async) · `delete('/conversations/{session_id}', status_code=204)` | `(session_id, p, s, c) → None` | The chat and its runs go. The audit trail stays: that's what it's for. |
| [`audit`](../../backend/src/atlas/api/v1/conversations.py#L37) (async) · `get('/audit')` | `(run_id, everyone, limit, p, s, c) → list[dict[str, Any]]` | Newest first. Your own events; admins can ask for everyone's. |

Uses: [api.deps](entry-points.md#atlas-api-deps), [container](core.md#atlas-container), [domain.models](domain.md#atlas-domain-models)

<a id="atlas-api-v1-library"></a>

### api.v1.library

[`backend/src/atlas/api/v1/library.py`](../../backend/src/atlas/api/v1/library.py) · 152 lines

> The local file library: folders, indexing preferences and the background job (local mode, owner only).

#### class `FolderIn(BaseModel)`

#### class `FolderPatch(BaseModel)`

#### class `Estimate(BaseModel)`

#### class `PrefsIn(BaseModel)`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`manager`](../../backend/src/atlas/api/v1/library.py#L21) | `(c, _) → LibraryManager` | The file library, for its owner in local mode only. |
| [`overview`](../../backend/src/atlas/api/v1/library.py#L71) (async) · `get('')` | `(lib) → dict[str, Any]` | GET /v1/library: the folders, the indexing job and the preferences. |
| [`events`](../../backend/src/atlas/api/v1/library.py#L77) (async) · `get('/events')` | `(request, lib) → StreamingResponse` | The overview now and whenever the job moves (checked every second; the per-folder counts, which query the index, at most every 10 s while nothing changes). |
| [`suggestions`](../../backend/src/atlas/api/v1/library.py#L92) (async) · `get('/suggestions')` | `(lib) → list[dict[str, Any]]` | GET /v1/library/suggestions: folders worth indexing on this computer (Documents, Pictures…). |
| [`browse`](../../backend/src/atlas/api/v1/library.py#L98) (async) · `get('/browse')` | `(path, lib) → dict[str, Any]` | GET /v1/library/browse: the sub-folders of a folder, for the folder picker. |
| [`estimate`](../../backend/src/atlas/api/v1/library.py#L104) (async) · `post('/estimate')` | `(body, lib) → dict[str, Any]` | POST /v1/library/estimate: how many files a folder has and how long indexing it would take. |
| [`add_folder`](../../backend/src/atlas/api/v1/library.py#L110) (async) · `post('/folders', status_code=201)` | `(body, lib) → dict[str, Any]` | POST /v1/library/folders: add a folder to index, with its file kinds and limits. |
| [`update_folder`](../../backend/src/atlas/api/v1/library.py#L118) (async) · `patch('/folders/{folder_id}')` | `(folder_id, body, lib) → dict[str, Any]` | PATCH /v1/library/folders/{id}: change a folder's file kinds, exclusions or limits. |
| [`remove_folder`](../../backend/src/atlas/api/v1/library.py#L125) (async) · `delete('/folders/{folder_id}', status_code=204)` | `(folder_id, forget, lib) → None` | DELETE /v1/library/folders/{id}: stop indexing a folder, and by default forget what was indexed from it. |
| [`preferences`](../../backend/src/atlas/api/v1/library.py#L131) (async) · `put('/preferences')` | `(body, lib) → dict[str, Any]` | PUT /v1/library/preferences: how indexing runs (gentle or fast, only on power, watching for changes). |
| [`control`](../../backend/src/atlas/api/v1/library.py#L138) (async) · `post('/{action}', status_code=202)` | `(action, lib) → dict[str, Any]` | scan \| pause \| resume \| cancel |
| [`failures`](../../backend/src/atlas/api/v1/library.py#L149) (async) · `get('/failures')` | `(lib) → list[dict[str, Any]]` | GET /v1/library/failures: files that couldn't be indexed, and why. |

<details><summary>1 internal function</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_checked`](../../backend/src/atlas/api/v1/library.py#L61) | `(fn, *args, **kw) → Any` | – |

</details>

Uses: [api.deps](entry-points.md#atlas-api-deps), [api.streams](entry-points.md#atlas-api-streams), [container](core.md#atlas-container), [core.errors](core.md#atlas-core-errors), [domain.models](domain.md#atlas-domain-models), [library.manager](library.md#atlas-library-manager)

<a id="atlas-api-v1-models"></a>

### api.v1.models

[`backend/src/atlas/api/v1/models.py`](../../backend/src/atlas/api/v1/models.py) · 184 lines

> Bring-your-own LLM and embedding profiles, plus the onboarding helpers:
>
> GET  /v1/models/presets              every supported way to bring a model
> POST /v1/models/discover             local model servers running on this machine (local mode)
> POST /v1/models/available            the models a provider offers for your key
> POST /v1/models/quick                create + test main (and small) profiles from a preset
> GET  /v1/models/openrouter/connect   "sign in with OpenRouter" (returns the URL to open)
> GET  /v1/models/openrouter/callback  OpenRouter sends the user back here (no Atlas login needed)

#### class `PresetBody(BaseModel)`

#### class `QuickBody(PresetBody)`

#### class `PullBody(BaseModel)`

#### class `ProfileBody(BaseModel)`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`presets`](../../backend/src/atlas/api/v1/models.py#L48) (async) · `get('/presets')` | `(p) → list[dict[str, Any]]` | GET /v1/models/presets: every supported way to bring a model, with what each needs. |
| [`discover`](../../backend/src/atlas/api/v1/models.py#L54) (async) · `post('/discover')` | `(p, c) → list[dict[str, Any]]` | POST /v1/models/discover: find model servers running on this computer (Ollama, LM Studio…). |
| [`available`](../../backend/src/atlas/api/v1/models.py#L62) (async) · `post('/available')` | `(body, p, c) → dict[str, Any]` | POST /v1/models/available: the models a provider offers for the given key. |
| [`quick`](../../backend/src/atlas/api/v1/models.py#L70) (async) · `post('/quick', status_code=201)` | `(body, p, s, c) → dict[str, Any]` | POST /v1/models/quick: create and test the main (and small) model profiles from a preset in one call. |
| [`ollama_list`](../../backend/src/atlas/api/v1/models.py#L103) (async) · `get('/ollama')` | `(base_url, p, c) → dict[str, Any]` | GET /v1/models/ollama: the models installed in Ollama, and which are loaded. |
| [`ollama_pull`](../../backend/src/atlas/api/v1/models.py#L110) (async) · `post('/ollama/pull')` | `(body, p, c) → dict[str, Any]` | POST /v1/models/ollama/pull: download a model into Ollama. |
| [`ollama_delete`](../../backend/src/atlas/api/v1/models.py#L117) (async) · `delete('/ollama/{model:path}', status_code=204)` | `(model, base_url, p, c) → None` | DELETE /v1/models/ollama/{name}: remove a model from Ollama. |
| [`openrouter_connect`](../../backend/src/atlas/api/v1/models.py#L124) (async) · `get('/openrouter/connect')` | `(p, s, c) → dict[str, str]` | GET /v1/models/openrouter/connect: the address to sign in with OpenRouter. |
| [`openrouter_callback`](../../backend/src/atlas/api/v1/models.py#L131) (async) · `get('/openrouter/callback')` | `(state, code, s, c) → HTMLResponse` | GET /v1/models/openrouter/callback: OpenRouter sends the browser back here with a key, which becomes a profile. |
| [`list_profiles`](../../backend/src/atlas/api/v1/models.py#L159) (async) · `get('')` | `(p, s, c) → list[dict[str, Any]]` | GET /v1/models: this person's model profiles (keys masked). |
| [`create_profile`](../../backend/src/atlas/api/v1/models.py#L166) (async) · `post('', status_code=201)` | `(body, p, s, c) → dict[str, Any]` | POST /v1/models: add a model profile. |
| [`test_profile`](../../backend/src/atlas/api/v1/models.py#L173) (async) · `post('/{profile_id}/test')` | `(profile_id, p, s, c) → dict[str, Any]` | POST /v1/models/{id}/test: call the model once to check it answers, and can do structured output. |
| [`delete_profile`](../../backend/src/atlas/api/v1/models.py#L180) (async) · `delete('/{profile_id}', status_code=204)` | `(profile_id, p, s, c) → None` | DELETE /v1/models/{id}: remove a model profile. |

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_check_params`](../../backend/src/atlas/api/v1/models.py#L38) | `(c, body) → dict[str, Any]` | – |
| [`_ollama_base`](../../backend/src/atlas/api/v1/models.py#L95) | `(c, base_url) → str` | – |

</details>

Uses: [api.deps](entry-points.md#atlas-api-deps), [container](core.md#atlas-container), [core.errors](core.md#atlas-core-errors), [core.security](core.md#atlas-core-security), [domain.models](domain.md#atlas-domain-models), [services](services.md#atlas-services)

<a id="atlas-api-v1-policies"></a>

### api.v1.policies

[`backend/src/atlas/api/v1/policies.py`](../../backend/src/atlas/api/v1/policies.py) · 46 lines

> The caller's own permission rules, plus their audit log. Org rules are admin-only.

#### class `RuleBody(BaseModel)`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`list_rules`](../../backend/src/atlas/api/v1/policies.py#L21) (async) · `get('')` | `(p, s, c) → list[dict[str, Any]]` | GET /v1/policies: the rules that apply to this person (the organisation's and their own). |
| [`add_rule`](../../backend/src/atlas/api/v1/policies.py#L28) (async) · `post('', status_code=201)` | `(body, p, s, c) → dict[str, Any]` | POST /v1/policies: add a rule; organisation-wide rules are for admins. |
| [`delete_rule`](../../backend/src/atlas/api/v1/policies.py#L35) (async) · `delete('/{rule_id}', status_code=204)` | `(rule_id, p, s, c) → None` | DELETE /v1/policies/{id}: remove one of this person's rules. |
| [`audit`](../../backend/src/atlas/api/v1/policies.py#L42) (async) · `get('/audit')` | `(p, s, c) → list[dict[str, Any]]` | GET /v1/policies/audit: what the rules decided for this person's tool calls. |

Uses: [api.deps](entry-points.md#atlas-api-deps), [container](core.md#atlas-container), [domain.models](domain.md#atlas-domain-models)

<a id="atlas-api-v1-preferences"></a>

### api.v1.preferences

[`backend/src/atlas/api/v1/preferences.py`](../../backend/src/atlas/api/v1/preferences.py) · 33 lines

> The caller's speed and cost settings (tools per request, tool descriptions, model tokens per request).

#### class `PreferencesBody(BaseModel)`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`get_preferences`](../../backend/src/atlas/api/v1/preferences.py#L22) (async) · `get('')` | `(p, s, c) → dict[str, Any]` | GET /v1/preferences: this person's speed and cost settings, with the defaults and allowed ranges. |
| [`put_preferences`](../../backend/src/atlas/api/v1/preferences.py#L29) (async) · `put('')` | `(body, p, s, c) → dict[str, Any]` | PUT /v1/preferences: change some of them; the rest stay as they are. |

Uses: [api.deps](entry-points.md#atlas-api-deps), [container](core.md#atlas-container), [domain.models](domain.md#atlas-domain-models)

<a id="atlas-api-v1-setup"></a>

### api.v1.setup

[`backend/src/atlas/api/v1/setup.py`](../../backend/src/atlas/api/v1/setup.py) · 33 lines

> First-run setup: what's done (a model, library folders) and whether the person finished the wizard.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`status`](../../backend/src/atlas/api/v1/setup.py#L15) (async) · `get('')` | `(p, s, c) → dict[str, Any]` | GET /v1/setup: what first-run setup has done (a model, library folders) and whether it's finished. |
| [`complete`](../../backend/src/atlas/api/v1/setup.py#L28) (async) · `post('/complete')` | `(p, s, c) → dict[str, bool]` | POST /v1/setup/complete: mark first-run setup as finished. |

Uses: [api.deps](entry-points.md#atlas-api-deps), [container](core.md#atlas-container), [domain.models](domain.md#atlas-domain-models)

<a id="atlas-api-v1-tools"></a>

### api.v1.tools

[`backend/src/atlas/api/v1/tools.py`](../../backend/src/atlas/api/v1/tools.py) · 209 lines

> Tool catalog for the caller: list, search, enable/disable, register one endpoint, add MCP servers and OpenAPI specs.

#### class `McpBody(BaseModel)`

#### class `OpenApiBody(BaseModel)`

#### class `ToolBody(ToolContract)`

#### class `EnableBody(BaseModel)`

#### class `RegistryAddBody(BaseModel)`

#### class `SignInAppBody(BaseModel)`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`list_tools`](../../backend/src/atlas/api/v1/tools.py#L51) (async) · `get('')` | `(everything, p, s, c) → list[dict[str, Any]]` | What you can use; with ?everything=true, the whole registry as you see it, each marked `offered` or not. |
| [`check_tool`](../../backend/src/atlas/api/v1/tools.py#L66) (async) · `post('/check')` | `(body, p, s, c) → dict[str, Any]` | A preview: the rules, the risk and the request this tool would make. Nothing is saved. |
| [`register_tool`](../../backend/src/atlas/api/v1/tools.py#L73) (async) · `post('', status_code=201)` | `(body, p, s, c) → dict[str, Any]` | Add one endpoint to the registry, or update it. See docs/TOOL_CONTRACT.md. |
| [`search_tools`](../../backend/src/atlas/api/v1/tools.py#L83) (async) · `get('/search')` | `(q, k, p, s, c) → list[dict[str, Any]]` | GET /v1/tools/search: the tools that best fit a request, as the planner would find them. |
| [`set_enabled`](../../backend/src/atlas/api/v1/tools.py#L95) (async) · `patch('/{tool_id}')` | `(tool_id, body, p, s, c) → dict[str, Any]` | PATCH /v1/tools/{id}: turn a tool on or off for this person. |
| [`remove_tool`](../../backend/src/atlas/api/v1/tools.py#L103) (async) · `delete('/{tool_id}', status_code=204)` | `(tool_id, p, s, c) → None` | DELETE /v1/tools/{id}: remove a tool this person added (admins: a shared one). |
| [`list_servers`](../../backend/src/atlas/api/v1/tools.py#L110) (async) · `get('/servers')` | `(p, s, c) → list[dict[str, Any]]` | GET /v1/tools/servers: this person's MCP servers and their status. |
| [`add_server`](../../backend/src/atlas/api/v1/tools.py#L117) (async) · `post('/servers', status_code=202)` | `(body, wait, p, c, rl) → dict[str, Any]` | POST /v1/tools/servers: add an MCP server by address, or a program on this computer (approved first). |
| [`search_registry`](../../backend/src/atlas/api/v1/tools.py#L136) (async) · `get('/registry')` | `(q, p, c) → list[dict[str, Any]]` | Servers in the official MCP Registry, with the ways each can be used here. |
| [`add_from_registry`](../../backend/src/atlas/api/v1/tools.py#L143) (async) · `post('/registry/add', status_code=202)` | `(body, wait, p, c, rl) → dict[str, Any]` | Add a server from the registry. A program to run comes back first as the exact command, for the person to approve; sending it again with approved: true adds it. The command is built from the registry's entry, not taken from the caller. |
| [`refresh_server`](../../backend/src/atlas/api/v1/tools.py#L154) (async) · `post('/servers/{server_id}/refresh', status_code=202)` | `(server_id, wait, p, c) → dict[str, str]` | POST /v1/tools/servers/{id}/refresh: read a server's tools again. |
| [`sign_in_server`](../../backend/src/atlas/api/v1/tools.py#L161) (async) · `post('/servers/{server_id}/sign-in')` | `(server_id, p, s, c) → dict[str, Any]` | For a server that asks for sign-in: the address of its sign-in page, and which site that is, to show the person before sending them there. The address is the sign-in itself (single use, ten minutes, tied to this person), not a reusable connect link. |
| [`set_sign_in_app`](../../backend/src/atlas/api/v1/tools.py#L175) (async) · `put('/servers/{server_id}/sign-in-app')` | `(server_id, body, p, s, c) → dict[str, Any]` | For a server whose sign-in doesn't let apps register themselves (GitHub's): the OAuth app the person made. |
| [`delete_server`](../../backend/src/atlas/api/v1/tools.py#L182) (async) · `delete('/servers/{server_id}', status_code=204)` | `(server_id, p, s, c) → None` | DELETE /v1/tools/servers/{id}: remove a server, its tools and its sign-in. |
| [`add_openapi`](../../backend/src/atlas/api/v1/tools.py#L189) (async) · `post('/openapi', status_code=201)` | `(body, p, s, c) → dict[str, Any]` | POST /v1/tools/openapi: add every operation of an OpenAPI spec as tools. |
| [`get_tool`](../../backend/src/atlas/api/v1/tools.py#L199) (async) · `get('/{tool_id}')` | `(tool_id, p, s, c) → dict[str, Any]` | One registry entry, as stored. Fixed hidden arguments stay out of it: imported tools can carry them. |

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_public`](../../backend/src/atlas/api/v1/tools.py#L43) | `(card) → dict[str, Any]` | – |
| [`_contract`](../../backend/src/atlas/api/v1/tools.py#L59) | `(body, p) → ToolContract` | – |

</details>

Uses: [api.deps](entry-points.md#atlas-api-deps), [container](core.md#atlas-container), [core.errors](core.md#atlas-core-errors), [domain.models](domain.md#atlas-domain-models), [services.onboarding](services.md#atlas-services-onboarding), [services.search.router](services.md#atlas-services-search-router)

<a id="atlas-api-v1-vault"></a>

### api.v1.vault

[`backend/src/atlas/api/v1/vault.py`](../../backend/src/atlas/api/v1/vault.py) · 210 lines

> The user's vault (credentials per app) and the connect flow a paused run links to.
>
>     GET    /v1/vault                       your credentials: kind, status, expiry, masked hint
>     PUT    /v1/vault/{app}                 add or replace an API key / token (optional label, expiry)
>     DELETE /v1/vault/{app}                 remove it
>     POST   /v1/vault/{app}/link            a connect link (sign in, or paste a key) for a UI button
>     GET    /v1/vault/providers             apps you can sign in to, and whether sign-in is set up
>     PUT    /v1/vault/providers/{app}       admin: the OAuth client registered with that provider
>
> No Atlas login needed (the signed link identifies the user and app, and expires):
>     GET    /v1/connect/{app}?t=…           OAuth app -> provider's sign-in page; others -> a key form
>     POST   /v1/connect/{app}               the key form's submit
>     GET    /v1/oauth/callback              the provider sends the user back here
>
> Saving a credential resumes every run of that user that was waiting for the app.

#### class `SecretBody(BaseModel)`

#### class `ProviderBody(BaseModel)`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`list_vault`](../../backend/src/atlas/api/v1/vault.py#L59) (async) · `get('/vault')` | `(p, s, c) → list[dict[str, Any]]` | GET /v1/vault: this person's credentials: kind, status, expiry and a masked hint. |
| [`put_secret`](../../backend/src/atlas/api/v1/vault.py#L66) (async) · `put('/vault/{app}')` | `(app, body, p, s, c) → dict[str, Any]` | PUT /v1/vault/{app}: add or replace an API key or token; runs waiting for that app carry on. |
| [`delete_secret`](../../backend/src/atlas/api/v1/vault.py#L80) (async) · `delete('/vault/{app}', status_code=204)` | `(app, p, s, c) → None` | DELETE /v1/vault/{app}: remove an app's credential. |
| [`connect_link`](../../backend/src/atlas/api/v1/vault.py#L87) (async) · `post('/vault/{app}/link')` | `(app, p, s, c) → dict[str, Any]` | POST /v1/vault/{app}/link: a signed link to connect an app (sign in, or paste a key), for a button. |
| [`list_providers`](../../backend/src/atlas/api/v1/vault.py#L95) (async) · `get('/vault/providers')` | `(p, s, c) → list[dict[str, Any]]` | GET /v1/vault/providers: the apps an admin has set up sign-in for. |
| [`put_provider`](../../backend/src/atlas/api/v1/vault.py#L102) (async) · `put('/vault/providers/{app}')` | `(app, body, p, s, c) → dict[str, Any]` | PUT /v1/vault/providers/{app}: an admin sets the OAuth client Atlas signs in to an app with. |
| [`connect_start`](../../backend/src/atlas/api/v1/vault.py#L139) (async) · `get('/connect/{app}', response_model=None)` | `(app, t, go, s, c) → RedirectResponse \| HTMLResponse` | GET /v1/connect/{app}: where a connect link leads: the app's sign-in page, or a form for a key. |
| [`connect_submit`](../../backend/src/atlas/api/v1/vault.py#L162) (async) · `post('/connect/{app}')` | `(app, t, secret, expires_days, s, c) → HTMLResponse` | POST /v1/connect/{app}: the key form's submit; runs waiting for that app carry on. |
| [`oauth_callback`](../../backend/src/atlas/api/v1/vault.py#L179) (async) · `get('/oauth/callback')` | `(state, code, error, s, c) → HTMLResponse` | GET /v1/oauth/callback: an app's sign-in sends the browser back here; the tokens are saved and waiting runs carry on. |

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_page`](../../backend/src/atlas/api/v1/vault.py#L113) | `(title, body, ok, status) → HTMLResponse` | – |
| [`_where_page`](../../backend/src/atlas/api/v1/vault.py#L122) | `(c, provider, go) → HTMLResponse` | Before an MCP server's sign-in: the server chose where its sign-in page is, so the person sees that site first (a hostile server could name a look-alike of a real one). |

</details>

Uses: [api.deps](entry-points.md#atlas-api-deps), [container](core.md#atlas-container), [core.errors](core.md#atlas-core-errors), [domain.models](domain.md#atlas-domain-models), [services.mcp_auth](services.md#atlas-services-mcpauth), [services.oauth](services.md#atlas-services-oauth)

## atlas/workers/

The cloud worker process that runs background jobs from Redis.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-workers) | – |
| [arq_worker.py](#atlas-workers-arqworker) | Cloud-mode worker: `atlas worker` (or `arq atlas.workers.arq_worker.WorkerSettings`). |

<a id="atlas-workers"></a>

### workers

[`backend/src/atlas/workers/__init__.py`](../../backend/src/atlas/workers/__init__.py) · 1 lines

<a id="atlas-workers-arqworker"></a>

### workers.arq_worker

[`backend/src/atlas/workers/arq_worker.py`](../../backend/src/atlas/workers/arq_worker.py) · 63 lines

> Cloud-mode worker: `atlas worker` (or `arq atlas.workers.arq_worker.WorkerSettings`).

#### class `WorkerSettings`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`startup`](../../backend/src/atlas/workers/arq_worker.py#L14) (async) | `(ctx) → None` | Start a worker: logging, and a container with its plugins. |
| [`shutdown`](../../backend/src/atlas/workers/arq_worker.py#L23) (async) | `(ctx) → None` | Stop a worker's container. |
| [`process_job`](../../backend/src/atlas/workers/arq_worker.py#L28) (async) | `(ctx, job) → None` | Run one job from the queue. A run's job delivered again after a worker died is skipped: the sweep picks the run up from its last save. |
| [`purge_expired`](../../backend/src/atlas/workers/arq_worker.py#L41) (async) | `(ctx) → None` | Hourly: drop expired sessions, refresh tokens and email links. |
| [`sweep_runs`](../../backend/src/atlas/workers/arq_worker.py#L50) (async) | `(ctx) → None` | Every minute: pick up runs whose worker died, and expire runs paused for too long. |

Uses: [container](core.md#atlas-container), [core.config](core.md#atlas-core-config), [core.logging](core.md#atlas-core-logging), [infra.db.repositories](infra.md#atlas-infra-db-repositories)

Used by: [cli](entry-points.md#atlas-cli)
