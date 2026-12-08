# Use cases: services

What Atlas does. The executor has its own page. Generated from the code by `docs/code-map/build.py`: edit the code's docstrings, or `docs/code-map/guide.json`, not this page.

[All reference pages](README.md) · [Code map](../code-map/index.html)

## atlas/services/

Use cases. Each service is built once in container.py and works on one person's data at a time. assistant.py runs a chat end to end; planner.py turns a request into a plan; run/ carries it out.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-services) | – |
| [assistant.py](#atlas-services-assistant) | Use cases: chat, approve, answer, undo. Each one runs as a background job: |
| [auth.py](#atlas-services-auth) | Authentication for the Atlas service itself (not third-party app auth). |
| [backup.py](#atlas-services-backup) | Back up and restore a local Atlas: one zip with everything in the data folder that matters. |
| [catalog.py](#atlas-services-catalog) | Tool registry backed by the database. |
| [chats.py](#atlas-services-chats) | Saved chats, as the app lists and reopens them, and the audit trail of what happened in them. (What the planner recalls of a chat is services/conversation.py; running a request is services/assistant.py.) |
| [connections.py](#atlas-services-connections) | The user's vault: credentials for the apps their tools use. |
| [conversation.py](#atlas-services-conversation) | What the planner remembers of a chat: a rolling summary plus the last few turns. |
| [desktop.py](#atlas-services-desktop) | Single-user (desktop) mode: one person's app on their own computer, with no accounts. |
| [elicit.py](#atlas-services-elicit) | Questions a running step is waiting on right now (see atlas.domain.elicitation for how a question is read, checked and answered). |
| [executor.py](#atlas-services-executor) | The executor lives in atlas.services.run, one file per part (see its __init__). This module keeps the old import path for what the rest of Atlas uses. |
| [flow.py](#atlas-services-flow) | A run as a graph the app can draw: its steps, what passed between them, and what each step was given and gave back. |
| [llm_onboarding.py](#atlas-services-llmonboarding) | Ways a user can bring a model, and the helpers that make each one a few clicks. |
| [mcp_auth.py](#atlas-services-mcpauth) | Sign-in for MCP servers: the MCP authorization spec (OAuth 2.1 with discovery), using the MCP SDK's helpers. |
| [menu.py](#atlas-services-menu) | The capability menu: how the planner model sees the tools it may use. |
| [models.py](#atlas-services-models) | Per-user model configuration (bring your own LLM and embeddings). |
| [oauth.py](#atlas-services-oauth) | OAuth 2.0 sign-in for app connections (authorization code + PKCE), and token refresh. |
| [onboarding.py](#atlas-services-onboarding) | Tool onboarding pipeline: list -> safety scan -> risk -> enrich -> store -> build views -> embed. |
| [planner.py](#atlas-services-planner) | Plan (LLM) -> Bind (router) -> Validate (rules), with scope expansion and one self-correction round. |
| [policies.py](#atlas-services-policies) | Builds a user's PolicyEngine from the database (org rules + their rules + their grants) and writes back grant changes and the audit trail after each run step. |
| [preferences.py](#atlas-services-preferences) | A person's speed and cost settings: how many tools the planner sees per request, when a model improves the descriptions of a server's tools, and how many model tokens one request may use. The server's settings (ATLAS_TOOL_BUDGET, ATLAS_MAX_TOKENS_PER_RUN) are the defaults; each person can change theirs in the Models screen. |
| [reactive.py](#atlas-services-reactive) | Outcome classification and the scoped reactive handler. |
| [servers.py](#atlas-services-servers) | MCP servers a person adds: by address, as a program on this computer, or from the official MCP Registry; signing in to them; refreshing and removing them. |
| [setup.py](#atlas-services-setup) | First-run setup: whether the person has finished the wizard (a model, library folders), kept per person. |
| [storage.py](#atlas-services-storage) | How much room Atlas takes on this computer, and keeping it inside the limit the person sets. |

<a id="atlas-services"></a>

### services

[`backend/src/atlas/services/__init__.py`](../../backend/src/atlas/services/__init__.py) · 1 lines

Used by: [api.v1.models](entry-points.md#atlas-api-v1-models), [cli](entry-points.md#atlas-cli)

<a id="atlas-services-assistant"></a>

### services.assistant

[`backend/src/atlas/services/assistant.py`](../../backend/src/atlas/services/assistant.py) · 641 lines

> Use cases: chat, approve, answer, undo. Each one runs as a background job:
>
>     chat -> (guard input) -> run row "queued" -> job: build user context -> session cache
>          -> plan -> execute -> save snapshot (waiting | done | failed)
>
> The snapshot is saved as a run goes, and a call with side effects goes on record before it starts. Running jobs
> keep a heartbeat, so the sweeper can tell a dead worker from a slow one and pick the run up from its last save.
>
> A user context contains only that user's tools, policies, credentials, MCP servers and
> models; the executor never sees anything else.

#### class `AssistantDeps(Protocol)`

What the assistant uses, and nothing more. The container provides it (container.py); the assistant reads these when it uses them, not once at the start, because the queue and plugins' pinned tools are set up after it.

#### class `AssistantService`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/assistant.py#L100) | `(c) → None` | – |
| [`context`](../../backend/src/atlas/services/assistant.py#L104) (async) | `(s, principal, models, cache) → RunContext` | Everything one run may use, for one person: their tools, rules, tool router, model, adapters (MCP, HTTP, native) and credentials. |
| [`chat`](../../backend/src/atlas/services/assistant.py#L127) (async) | `(principal, session_id, text, *, wait) → dict[str, Any]` | Take a message: check it, save it as a queued run (or a refused one), and queue the job that plans and runs it. |
| [`command`](../../backend/src/atlas/services/assistant.py#L151) (async) | `(principal, run_id, action, payload, *, wait) → dict[str, Any]` | Approve, answer, stop or undo a run. A live answer goes straight to a waiting tool; anything else is checked against what the run is waiting for, then queued. |
| [`view`](../../backend/src/atlas/services/assistant.py#L200) (async) | `(principal, run_id) → dict[str, Any]` | A run as the app shows it: status, plan and step states, what it's waiting for (and until when), reply, notes and timings. |
| [`trace`](../../backend/src/atlas/services/assistant.py#L227) (async) | `(principal, run_id) → list[dict[str, Any]]` | A run's event log, for its owner. |
| [`handle_job`](../../backend/src/atlas/services/assistant.py#L233) (async) | `(job) → None` | Run one background job (start, resume, recover, read a server's tools…), with a heartbeat while it works, and tell the live view when it's done. |
| [`keep_sweeping`](../../backend/src/atlas/services/assistant.py#L478) (async) | `() → None` | Local mode, where runs live and die with this process: everything active at startup was cut off. |
| [`sweep`](../../backend/src/atlas/services/assistant.py#L485) (async) | `(abandoned_after) → None` | One pass of the sweeper: pick up runs whose worker died, and expire pauses nobody answered. |
| [`resume_after_connect`](../../backend/src/atlas/services/assistant.py#L556) (async) | `(user_id, auth_ref) → list[str]` | A credential was just saved: resume every run of this user that was waiting for that app. |
| [`reindex_after_connect`](../../backend/src/atlas/services/assistant.py#L574) (async) | `(user_id, auth_ref) → list[str]` | A credential was just saved: MCP servers that use it are read again (one that asked for sign-in gets its tools now). |

<details><summary>18 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_heartbeat`](../../backend/src/atlas/services/assistant.py#L245) (async) | `(run_id) → None` | – |
| [`_handle_job`](../../backend/src/atlas/services/assistant.py#L254) (async) | `(job) → None` | – |
| [`_start`](../../backend/src/atlas/services/assistant.py#L279) (async) | `(s, principal, run_id) → None` | – |
| [`_unsigned_servers`](../../backend/src/atlas/services/assistant.py#L358) (async) | `(s, user_id, request) → tuple[list[Any], list[Any]]` | The person's servers still waiting for sign-in that the request names, and all of them. |
| [`_wait_for_sign_in`](../../backend/src/atlas/services/assistant.py#L365) (async) | `(s, principal, row, servers) → None` | – |
| [`_plan_again`](../../backend/src/atlas/services/assistant.py#L378) (async) | `(s, row) → bool` | A run waiting for sign-in, planned now if every server it waits for has its tools. False if one doesn't. |
| [`_after_tools_read`](../../backend/src/atlas/services/assistant.py#L393) (async) | `(user_id, server_id) → None` | – |
| [`_signed_in`](../../backend/src/atlas/services/assistant.py#L402) (async) | `(user_id, run_id, auth_ref) → None` | The sign-in for a server this request waits for just arrived: the chat says so straight away. |
| [`_sign_in_command`](../../backend/src/atlas/services/assistant.py#L420) (async) | `(s, row, action) → None` | Stop, or "I've signed in", on a run waiting for sign-in. It has no plan yet, so the executor isn't involved. |
| [`_resume`](../../backend/src/atlas/services/assistant.py#L433) (async) | `(s, principal, run_id, action, payload) → None` | – |
| [`_checkpointer`](../../backend/src/atlas/services/assistant.py#L462) | `(extra) → Callable[[Run], Awaitable[None]]` | Saves a run mid-flight, in its own session: parallel steps can ask at once, and the job's session is theirs. |
| [`_pause_limit`](../../backend/src/atlas/services/assistant.py#L475) | `(kind) → float` | – |
| [`_pick_up_abandoned`](../../backend/src/atlas/services/assistant.py#L493) (async) | `(abandoned_after) → None` | – |
| [`_expire_paused`](../../backend/src/atlas/services/assistant.py#L503) (async) | `() → None` | – |
| [`_recover`](../../backend/src/atlas/services/assistant.py#L519) (async) | `(s, principal, run_id) → None` | – |
| [`_save`](../../backend/src/atlas/services/assistant.py#L537) (async) | `(s, run, ctx, cache, extra) → None` | – |
| [`_index_mcp`](../../backend/src/atlas/services/assistant.py#L584) (async) | `(s, principal, server_id) → None` | – |
| [`_enrich_mcp`](../../backend/src/atlas/services/assistant.py#L603) (async) | `(s, principal, server_id, names) → None` | – |

</details>

#### Functions

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_stored`](../../backend/src/atlas/services/assistant.py#L614) (async) | `(s, run_id, snap) → dict[str, Any]` | The snapshot with each large result replaced by a reference to its row. A run is saved many times while it works; a big file read would otherwise be rewritten (and re-encrypted) at every save. Unchanged results aren't written again. |
| [`_loaded`](../../backend/src/atlas/services/assistant.py#L630) (async) | `(s, run_id, snap) → dict[str, Any]` | – |

</details>

Constants: `HEARTBEAT_S`, `ABANDONED_S`, `SWEEP_S`, `MAX_RECOVERIES`, `STORED_ABOVE`

Uses: [core.changes](core.md#atlas-core-changes), [core.config](core.md#atlas-core-config), [core.errors](core.md#atlas-core-errors), [core.logging](core.md#atlas-core-logging), [core.security](core.md#atlas-core-security), [domain.guardrails.input_guard](domain.md#atlas-domain-guardrails-inputguard), [domain.models](domain.md#atlas-domain-models), [domain.session_cache](domain.md#atlas-domain-sessioncache), [infra.adapters.base](infra.md#atlas-infra-adapters-base), [infra.adapters.http](infra.md#atlas-infra-adapters-http), [infra.adapters.mcp](infra.md#atlas-infra-adapters-mcp), [infra.adapters.mcp_local](infra.md#atlas-infra-adapters-mcplocal), [infra.adapters.native](infra.md#atlas-infra-adapters-native), [infra.db.repositories](infra.md#atlas-infra-db-repositories), [infra.db.session](infra.md#atlas-infra-db-session), [infra.llm.base](infra.md#atlas-infra-llm-base), [infra.queue.jobs](infra.md#atlas-infra-queue-jobs), [services.catalog](services.md#atlas-services-catalog), [services.connections](services.md#atlas-services-connections), [services.conversation](services.md#atlas-services-conversation), [services.elicit](services.md#atlas-services-elicit), [services.executor](services.md#atlas-services-executor), [services.mcp_auth](services.md#atlas-services-mcpauth), [services.models](services.md#atlas-services-models), [services.onboarding](services.md#atlas-services-onboarding), [services.planner](services.md#atlas-services-planner), [services.policies](services.md#atlas-services-policies), [services.preferences](services.md#atlas-services-preferences), [services.search.router](services.md#atlas-services-search-router), [services.search.tool_index](services.md#atlas-services-search-toolindex), [services.storage](services.md#atlas-services-storage)

Used by: [container](core.md#atlas-container), [services.flow](services.md#atlas-services-flow)

<a id="atlas-services-auth"></a>

### services.auth

[`backend/src/atlas/services/auth.py`](../../backend/src/atlas/services/auth.py) · 365 lines

> Authentication for the Atlas service itself (not third-party app auth).
>
> - Passwords: scrypt + per-user salt, constant-time compare, lockout after 5 failures. Unknown
>   emails cost the same time as wrong passwords, and sign-up/reset never reveal whether an email
>   has an account when verification is on.
> - Sessions: each sign-in (a browser or an app) is a row. Access tokens are short-lived JWTs that
>   carry the session id, so ending a session ends its access tokens immediately.
> - Refresh tokens: opaque, stored only as SHA-256, single use. Presenting one that was already used
>   (after a short grace for two tabs refreshing at once) means it was copied: the session is ended.
> - Email links: verification and password reset, single use, stored as hashes, sent by the worker.
> - Device tokens: for the desktop companion / CLI; scoped, listed and revocable.
> - Single-user (desktop) mode replaces sign-up and passwords with a launch token: see services/desktop.py.
> - Signing keys rotate: tokens signed with ATLAS_PREVIOUS_SECRET_KEYS are still accepted.

#### class `AuthService`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/auth.py#L60) | `(settings) → None` | – |
| [`register`](../../backend/src/atlas/services/auth.py#L69) (async) | `(s, email, password) → dict[str, Any]` | Create an account and send the email confirmation link. The first account is the admin when the server allows it (first_user_admin); later ones need open registration. |
| [`create_admin`](../../backend/src/atlas/services/auth.py#L98) (async) | `(s, email, password) → dict[str, Any]` | From the terminal (`atlas create-admin`): verified, admin, ignores closed registration. |
| [`resend_verification`](../../backend/src/atlas/services/auth.py#L113) (async) | `(s, email) → None` | Send a new confirmation link, if the account exists and isn't confirmed yet. Says nothing either way. |
| [`verify_email`](../../backend/src/atlas/services/auth.py#L119) (async) | `(s, token) → dict[str, Any]` | Confirm an email address with the single-use token from the link. |
| [`forgot_password`](../../backend/src/atlas/services/auth.py#L128) (async) | `(s, email) → None` | Email a password reset link, if the account exists. Says nothing either way. |
| [`reset_password`](../../backend/src/atlas/services/auth.py#L141) (async) | `(s, token, password) → dict[str, Any]` | Set a new password with the single-use reset token, and end every session. |
| [`login`](../../backend/src/atlas/services/auth.py#L160) (async) | `(s, email, password, *, client, ip, user_agent) → dict[str, Any]` | Sign in with email and password: a new session with an access token and a refresh token. |
| [`check_password`](../../backend/src/atlas/services/auth.py#L170) (async) | `(s, user, password, wrong) → None` | Constant-time check with lockout: 5 wrong guesses lock the account for 5 minutes. |
| [`start_session`](../../backend/src/atlas/services/auth.py#L183) (async) | `(s, user, *, client, ip, user_agent, idle_s) → dict[str, Any]` | A new signed-in session and its first tokens. `idle_s` ends it after that long unused. |
| [`refresh`](../../backend/src/atlas/services/auth.py#L190) (async) | `(s, refresh_token, *, ip, user_agent) → dict[str, Any]` | Swap a refresh token for new tokens. Each works once: one used again after a short grace period ends its session, since it must have been copied. |
| [`logout`](../../backend/src/atlas/services/auth.py#L215) (async) | `(s, *, access_token, refresh_token) → None` | Ends the session the token belongs to. Either token is enough, and an expired access token still identifies its session. |
| [`logout_all`](../../backend/src/atlas/services/auth.py#L230) (async) | `(s, p, *, keep_current) → int` | End every session of this account, optionally keeping the current one. |
| [`sessions`](../../backend/src/atlas/services/auth.py#L235) (async) | `(s, p) → list[dict[str, Any]]` | Where this account is signed in: client, browser, address, and when each was last used. |
| [`end_session`](../../backend/src/atlas/services/auth.py#L241) (async) | `(s, p, session_id) → None` | Sign one of this account's sessions out. |
| [`change_password`](../../backend/src/atlas/services/auth.py#L246) (async) | `(s, p, current, new) → dict[str, Any]` | Change the password, given the current one; other sessions are signed out. |
| [`me`](../../backend/src/atlas/services/auth.py#L259) (async) | `(s, p) → dict[str, Any]` | The signed-in account: email, role, scopes and whether the email is confirmed. |
| [`issue_device_token`](../../backend/src/atlas/services/auth.py#L269) (async) | `(s, user_id, name, scopes) → dict[str, str]` | A long-lived token for a device or script, limited to the device scopes. Shown once. |
| [`devices`](../../backend/src/atlas/services/auth.py#L277) (async) | `(s, p) → list[dict[str, Any]]` | The device tokens this account has issued. |
| [`revoke_device`](../../backend/src/atlas/services/auth.py#L282) (async) | `(s, p, device_id) → None` | Revoke one of this account's device tokens. |
| [`principal`](../../backend/src/atlas/services/auth.py#L288) (async) | `(s, token, channel) → Principal` | Who a token belongs to: an access token (its session must still be alive) or a device token. |

<details><summary>7 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_issue`](../../backend/src/atlas/services/auth.py#L307) (async) | `(s, user, session) → dict[str, Any]` | – |
| [`_decode`](../../backend/src/atlas/services/auth.py#L317) | `(token, *, verify_exp) → dict[str, Any]` | – |
| [`_ttl`](../../backend/src/atlas/services/auth.py#L331) | `(idle_s) → int` | – |
| [`_set_password`](../../backend/src/atlas/services/auth.py#L334) | `(user, password) → None` | – |
| [`_send_verification`](../../backend/src/atlas/services/auth.py#L338) (async) | `(s, user) → None` | – |
| [`_link`](../../backend/src/atlas/services/auth.py#L345) | `(kind, token) → str` | – |
| [`_mail`](../../backend/src/atlas/services/auth.py#L350) (async) | `(to, subject, text) → None` | – |

</details>

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`check_password`](../../backend/src/atlas/services/auth.py#L50) | `(password, email) → None` | Refuse a password that's too short, too long, or too easy to guess (common, repetitive, or the email itself). |
| [`require_scope`](../../backend/src/atlas/services/auth.py#L361) | `(p, scope) → None` | Raise Forbidden unless the caller's token carries `scope`. |

<details><summary>1 internal function</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_alive`](../../backend/src/atlas/services/auth.py#L357) | `(session, now) → bool` | – |

</details>

Constants: `USER_SCOPES`, `ADMIN_SCOPES`, `DEVICE_SCOPES`, `REFRESH_GRACE_S`, `SESSION_MAX_AGE_S`, `_EMAIL`, `_COMMON`, `_DUMMY_HASH`

Uses: [core.config](core.md#atlas-core-config), [core.errors](core.md#atlas-core-errors), [core.logging](core.md#atlas-core-logging), [core.security](core.md#atlas-core-security), [domain.models](domain.md#atlas-domain-models), [infra.db](infra.md#atlas-infra-db), [infra.db.repositories](infra.md#atlas-infra-db-repositories), [infra.email](infra.md#atlas-infra-email)

Used by: [api.deps](entry-points.md#atlas-api-deps), [container](core.md#atlas-container), [services.desktop](services.md#atlas-services-desktop)

<a id="atlas-services-backup"></a>

### services.backup

[`backend/src/atlas/services/backup.py`](../../backend/src/atlas/services/backup.py) · 114 lines

> Back up and restore a local Atlas: one zip with everything in the data folder that matters.
>
> atlas.db      accounts, models, connections (credentials stay encrypted), policies, runs
> library.db    the file library's index (copied with SQLite's backup API, so a running app is fine)
> library.json  library folders and preferences
> keys.enc      only with a backup passphrase: the two local keys, encrypted with it (scrypt + Fernet).
>               Without them the saved API keys, app sign-ins, chats and audit details can be read only where
>               the OS keychain still holds the keys (this user on this computer).

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`backup`](../../backend/src/atlas/services/backup.py#L30) | `(data_dir, dest, *, keys, passphrase) → dict[str, Any]` | Zip what matters in the data folder (Atlas's database, the library's index and folder settings) into `dest`, optionally with the encryption keys, which then need a passphrase. |
| [`restore`](../../backend/src/atlas/services/backup.py#L65) | `(archive, data_dir, *, passphrase, force) → dict[str, Any]` | Into an empty data folder (or over one with force). Returns what was restored and what to know. |

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_version`](../../backend/src/atlas/services/backup.py#L103) | `() → str` | – |
| [`_fernet`](../../backend/src/atlas/services/backup.py#L111) | `(passphrase, salt) → Fernet` | – |

</details>

Constants: `FORMAT`, `DATABASES`, `FILES`

<a id="atlas-services-catalog"></a>

### services.catalog

[`backend/src/atlas/services/catalog.py`](../../backend/src/atlas/services/catalog.py) · 106 lines

> Tool registry backed by the database.
>
> System tools (owner NULL) come from the native registry and are synced at startup.
> User tools come from that user's MCP servers / OpenAPI specs and are visible only to them.
> `toolset(user_id)` is the only way the rest of the system sees tools.

#### class `CatalogService`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/catalog.py#L33) | `(index) → None` | – |
| [`version`](../../backend/src/atlas/services/catalog.py#L37) (async) | `(s) → int` | The catalog's version: it goes up whenever any tool changes, so cached tool sets know they're stale. |
| [`toolset`](../../backend/src/atlas/services/catalog.py#L41) (async) | `(s, user_id) → ToolSet` | Every tool this person can see (built-in, shared and their own), cached until the catalog changes. |
| [`upsert`](../../backend/src/atlas/services/catalog.py#L52) (async) | `(s, card, *, owner_id, embedder, server_id) → tuple[str, bool]` | Store a tool card, and index it for search if it changed. A change in what the tool does drops the grants given for the old one. |
| [`sync_natives`](../../backend/src/atlas/services/catalog.py#L68) (async) | `(s, registry, embedder) → int` | Store the built-in tools from the native registry (at startup). |
| [`sync_shared`](../../backend/src/atlas/services/catalog.py#L78) (async) | `(s, cards, embedder) → int` | Add or update tools in the shared catalog (imported once, visible to every user; each user still needs their own credentials to call them). |
| [`bump`](../../backend/src/atlas/services/catalog.py#L89) (async) | `(s) → None` | Mark the catalog as changed: cached tool sets and search indexes are rebuilt. |
| [`set_enabled`](../../backend/src/atlas/services/catalog.py#L95) (async) | `(s, user_id, tool_id, enabled) → None` | Turn a tool on or off for one person. |
| [`entry`](../../backend/src/atlas/services/catalog.py#L100) (async) | `(s, user_id, tool_id, *, admin) → tuple[Any, ToolCard, bool]` | One tool this person can see, as stored: its row, its card, and whether it's theirs to change (their own, or a shared one for an admin; never a built-in). |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`card_payload`](../../backend/src/atlas/services/catalog.py#L22) | `(card) → dict[str, Any]` | A tool card as stored in the database (without the fields the row itself holds). |

<details><summary>1 internal function</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_behaviour`](../../backend/src/atlas/services/catalog.py#L27) | `(card) → tuple[Any, ...]` | What a tool does, as opposed to how it's described (rewritten descriptions don't count). |

</details>

Constants: `_SKIP_IN_DB`

Uses: [domain.models](domain.md#atlas-domain-models), [infra.adapters.native](infra.md#atlas-infra-adapters-native), [infra.db.repositories](infra.md#atlas-infra-db-repositories), [infra.embeddings.providers](infra.md#atlas-infra-embeddings-providers), [services.search.tool_index](services.md#atlas-services-search-toolindex)

Used by: [container](core.md#atlas-container), [integrations.benchmark](integrations-and-plugins.md#atlas-integrations-benchmark), [services.assistant](services.md#atlas-services-assistant), [services.onboarding](services.md#atlas-services-onboarding), [services.servers](services.md#atlas-services-servers)

<a id="atlas-services-chats"></a>

### services.chats

[`backend/src/atlas/services/chats.py`](../../backend/src/atlas/services/chats.py) · 60 lines

> Saved chats, as the app lists and reopens them, and the audit trail of what happened in them. (What the planner
> recalls of a chat is services/conversation.py; running a request is services/assistant.py.)

#### class `ChatService`

| Name | Arguments | What it does |
|---|---|---|
| [`of`](../../backend/src/atlas/services/chats.py#L16) (async) | `(s, user_id) → list[dict[str, Any]]` | This person's chats, newest first, each with a title (the first message, for older chats). |
| [`open`](../../backend/src/atlas/services/chats.py#L30) (async) | `(s, user_id, session_id) → tuple[Any, list[str]]` | The chat, and its latest runs' ids, oldest first (the caller shows each run: AssistantService.view). |
| [`delete`](../../backend/src/atlas/services/chats.py#L38) (async) | `(s, user_id, session_id) → None` | The chat and its runs go. The audit trail stays: that's what it's for. |
| [`runs`](../../backend/src/atlas/services/chats.py#L47) (async) | `(s, user_id) → list[dict[str, Any]]` | Every run this person has sent, newest first. |
| [`audit`](../../backend/src/atlas/services/chats.py#L52) (async) | `(s, user_id, *, run_id, everyone, admin, limit) → list[dict[str, Any]]` | Newest first. The person's own events; admins can ask for everyone's. |

Constants: `MAX_RUNS_SHOWN`

Uses: [core.errors](core.md#atlas-core-errors), [infra.db.repositories](infra.md#atlas-infra-db-repositories)

Used by: [container](core.md#atlas-container)

<a id="atlas-services-connections"></a>

### services.connections

[`backend/src/atlas/services/connections.py`](../../backend/src/atlas/services/connections.py) · 222 lines

> The user's vault: credentials for the apps their tools use.
>
> Kinds:
>     api_key / token   the user pastes it (optionally with an expiry date); stored encrypted
>     oauth2            Atlas ran the sign-in; access + refresh tokens stored encrypted, refreshed
>                       automatically shortly before they expire (and right after an API rejects them)
>     nango             Nango holds the OAuth token; Atlas fetches a fresh one per run
>
> Each credential has a status: active, expired (past its expiry, or a refresh failed) or invalid
> (an API rejected it). Only active credentials are handed to a run; anything else makes the run
> pause and ask the user to sign in again or update the key, with a signed link that works without
> logging in to Atlas (it expires, and only identifies the user and app).

#### class `ConnectionService`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/connections.py#L37) | `(cipher, *, settings, oauth, nango_url, nango_secret, http) → None` | – |
| [`save`](../../backend/src/atlas/services/connections.py#L44) (async) | `(s, user_id, auth_ref, *, kind, secret, label, expires_at, refresh_token, scopes) → None` | Store a credential for an app, encrypted, and mark it active. |
| [`save_oauth`](../../backend/src/atlas/services/connections.py#L52) (async) | `(s, user_id, auth_ref, tokens) → None` | Store the tokens a sign-in returned (access, refresh, expiry, scopes). |
| [`add_token`](../../backend/src/atlas/services/connections.py#L57) (async) | `(s, user_id, auth_ref, token) → None` | Store a token the person pasted. |
| [`add_nango`](../../backend/src/atlas/services/connections.py#L61) (async) | `(s, user_id, auth_ref, connection_id) → None` | Record an app connected through Nango (Nango holds the credential). |
| [`remove`](../../backend/src/atlas/services/connections.py#L66) (async) | `(s, user_id, auth_ref) → None` | Delete an app's credential. |
| [`forget`](../../backend/src/atlas/services/connections.py#L70) (async) | `(s, user_id, auth_ref) → bool` | Remove a sign-in, and first tell the service it's no longer used, where it says how: deleting Atlas's copy alone leaves the tokens working until they expire. Returns whether the service confirmed. |
| [`mark`](../../backend/src/atlas/services/connections.py#L84) (async) | `(s, user_id, auth_ref, status, error) → None` | Record a credential's status (expired, invalid…) and the error that showed it. |
| [`list`](../../backend/src/atlas/services/connections.py#L101) (async) | `(s, user_id) → list[dict[str, Any]]` | This person's credentials as the app shows them: kind, status, expiry and a masked hint, never the secret. |
| [`finished_sign_in`](../../backend/src/atlas/services/connections.py#L116) (async) | `(s, state) → str` | The app a sign-in already finished for (its auth_ref), when its link is opened again; "" otherwise. A sign-in link works once, so the second visit is refused, but it shouldn't read as a failure. |
| [`link`](../../backend/src/atlas/services/connections.py#L125) | `(user_id, auth_ref) → str` | A link the user can open in any browser to sign in or paste a key for this app. |
| [`verify_link`](../../backend/src/atlas/services/connections.py#L132) | `(token, auth_ref) → str` | Check a connect link's signed token; the person it's for. Raises PermissionError for an expired or forged link. |
| [`vault`](../../backend/src/atlas/services/connections.py#L149) (async) | `(s, user_id) → UserVault` | This person's credentials, decrypted, for one run (expired ones left out, Nango ones fetched). |
| [`after_run`](../../backend/src/atlas/services/connections.py#L189) (async) | `(s, user_id, vault) → builtins.list[str]` | Persist what the run learned: last use, and credentials an API rejected. Rejected OAuth credentials get one immediate refresh; returns the apps that work again (so the run can resume). |

<details><summary>4 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_status`](../../backend/src/atlas/services/connections.py#L92) | `(row, now) → str` | – |
| [`_settings`](../../backend/src/atlas/services/connections.py#L143) | `() → Settings` | – |
| [`_refresh`](../../backend/src/atlas/services/connections.py#L174) (async) | `(s, user_id, c) → bool` | – |
| [`_nango_token`](../../backend/src/atlas/services/connections.py#L211) (async) | `(provider_config_key, connection_id) → str \| None` | – |

</details>

Constants: `REFRESH_MARGIN_S`, `EXPIRING_SOON_S`

Uses: [core.config](core.md#atlas-core-config), [core.logging](core.md#atlas-core-logging), [core.security](core.md#atlas-core-security), [infra.adapters.base](infra.md#atlas-infra-adapters-base), [infra.db.repositories](infra.md#atlas-infra-db-repositories), [services.oauth](services.md#atlas-services-oauth)

Used by: [container](core.md#atlas-container), [services.assistant](services.md#atlas-services-assistant), [services.servers](services.md#atlas-services-servers)

<a id="atlas-services-conversation"></a>

### services.conversation

[`backend/src/atlas/services/conversation.py`](../../backend/src/atlas/services/conversation.py) · 110 lines

> What the planner remembers of a chat: a rolling summary plus the last few turns.
>
> Turns are the runs of a session, so nothing is stored twice. When enough have piled up, the older ones fold into the
> summary and stop being sent. Everything recalled here passed through tools and models, so it's cleaned, size-limited
> and fenced as untrusted, and a plan that saw it is marked: values in it may come from history rather than from what
> the user just said (see Executor._outbound).

#### class `Turn`

| Name | Arguments | What it does |
|---|---|---|
| [`text`](../../backend/src/atlas/services/conversation.py#L46) | `() → str` | The turn as the planner reads it: what the person asked, and what Atlas answered (and which tools it used). |

#### class `Recalled`

| Name | Arguments | What it does |
|---|---|---|
| [`last_request`](../../backend/src/atlas/services/conversation.py#L58) | `() → str` | The person's previous message, so a follow-up like "send that to them" can be searched with it. |
| [`prompt`](../../backend/src/atlas/services/conversation.py#L62) | `() → str` | The summary and recent turns, fenced as untrusted, for the planner's prompt; "" for a new chat. |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`guarded`](../../backend/src/atlas/services/conversation.py#L34) | `(text, limit) → str` | Safe to show a model again: see clean_text. |
| [`recall`](../../backend/src/atlas/services/conversation.py#L79) (async) | `(s, user_id, session_id, run_id, llm) → Recalled` | Commits: a fold calls a model, and no write lock should be held while it thinks. |

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_turn`](../../backend/src/atlas/services/conversation.py#L70) | `(row) → Turn` | – |
| [`_fold`](../../backend/src/atlas/services/conversation.py#L97) (async) | `(llm, summary, turns) → str` | The new summary, or "" to keep the old one: older turns then just drop out of context until the next try. |

</details>

Constants: `KEEP_TURNS`, `FOLD_AT`, `MAX_REQUEST_CHARS`, `MAX_REPLY_CHARS`, `MAX_SUMMARY_CHARS`, `SETTLED`

Uses: [core.logging](core.md#atlas-core-logging), [domain.guardrails.output_guard](domain.md#atlas-domain-guardrails-outputguard), [domain.guardrails.patterns](domain.md#atlas-domain-guardrails-patterns), [infra.db](infra.md#atlas-infra-db), [infra.db.repositories](infra.md#atlas-infra-db-repositories), [infra.llm.base](infra.md#atlas-infra-llm-base), [infra.llm.outputs](infra.md#atlas-infra-llm-outputs), [infra.llm.prompts](infra.md#atlas-infra-llm-prompts)

Used by: [services.assistant](services.md#atlas-services-assistant)

<a id="atlas-services-desktop"></a>

### services.desktop

[`backend/src/atlas/services/desktop.py`](../../backend/src/atlas/services/desktop.py) · 134 lines

> Single-user (desktop) mode: one person's app on their own computer, with no accounts.
>
> - Owner: one built-in account owns everything. An existing local database keeps its oldest admin as owner.
> - Opening the app: the process makes a random launch token and writes it to `<data_dir>/launch.json`
>   (readable only by this OS user). The desktop shell or `atlas open` puts it in the URL #fragment; the page
>   swaps it for a normal session (cookie + access token). Each token works once, then a new one is written.
>   Websites in the browser can't read the file, so they can't open a session on 127.0.0.1.
> - App lock (optional): a passphrase. With one set, opening needs the passphrase instead of the launch token,
>   and sessions end after `app_lock_idle_s` unused. Wrong guesses lock it for 5 minutes, as with passwords.

#### class `DesktopService`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/desktop.py#L36) | `(settings, auth) → None` | – |
| [`new_launch_token`](../../backend/src/atlas/services/desktop.py#L43) | `() → str` | Makes the next one-time token and records it with the URL for the shell / `atlas open`. |
| [`launch_url`](../../backend/src/atlas/services/desktop.py#L50) | `() → str` | The address that opens the desktop app, with its one-time launch token. |
| [`owner`](../../backend/src/atlas/services/desktop.py#L58) (async) | `(s) → m.User` | The computer's owner account, created on first start. |
| [`status`](../../backend/src/atlas/services/desktop.py#L73) (async) | `(s) → dict[str, Any]` | Whether the app lock is on, and after how long idle it locks. |
| [`open`](../../backend/src/atlas/services/desktop.py#L78) (async) | `(s, *, launch_token, passphrase, client, ip, user_agent) → dict[str, Any]` | Open the app: with the launch token, or the passphrase when the app lock is on. A new session for the owner. |
| [`set_lock`](../../backend/src/atlas/services/desktop.py#L95) (async) | `(s, p, passphrase, current) → dict[str, Any]` | Sets, changes (passphrase) or removes (None) the lock. Changing or removing needs the current one. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_launch_ok`](../../backend/src/atlas/services/desktop.py#L54) | `(token) → bool` | – |

</details>

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`read_launch_file`](../../backend/src/atlas/services/desktop.py#L128) | `(data_dir) → dict[str, Any]` | The running app's address and launch token, from the data folder (`atlas open` uses it). |

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_locked`](../../backend/src/atlas/services/desktop.py#L115) | `(user) → bool` | – |
| [`_write_private`](../../backend/src/atlas/services/desktop.py#L119) | `(path, data) → None` | Atomic write, readable only by this OS user (0600; on Windows the user profile's ACL applies). |

</details>

Constants: `OWNER_EMAIL`, `NO_PASSPHRASE`

Uses: [core.config](core.md#atlas-core-config), [core.errors](core.md#atlas-core-errors), [core.security](core.md#atlas-core-security), [domain.models](domain.md#atlas-domain-models), [infra.db](infra.md#atlas-infra-db), [infra.db.repositories](infra.md#atlas-infra-db-repositories), [services.auth](services.md#atlas-services-auth)

Used by: [api.deps](entry-points.md#atlas-api-deps), [api.v1.auth](entry-points.md#atlas-api-v1-auth), [cli](entry-points.md#atlas-cli), [container](core.md#atlas-container)

<a id="atlas-services-elicit"></a>

### services.elicit

[`backend/src/atlas/services/elicit.py`](../../backend/src/atlas/services/elicit.py) · 44 lines

> Questions a running step is waiting on right now (see atlas.domain.elicitation for how a question is read,
> checked and answered).

#### class `LiveQuestions`

Questions a running step is waiting on right now, by run: an answer sent while the call is still open goes straight to it, without the run having to pause and start the step again. With Executor.elicit_wait_s = 0 the run always pauses instead.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/elicit.py#L19) | `() → None` | – |
| [`open`](../../backend/src/atlas/services/elicit.py#L22) | `(run_id, user_id, q) → asyncio.Future[dict[str, Any]]` | Hold a tool's question open for this run; the future gets the person's answer. |
| [`close`](../../backend/src/atlas/services/elicit.py#L28) | `(run_id) → None` | Stop holding the run's question (answered, or the wait is over). |
| [`question`](../../backend/src/atlas/services/elicit.py#L32) | `(run_id, user_id) → dict[str, Any] \| None` | The question this run is waiting on right now, if this person may answer it. |
| [`deliver`](../../backend/src/atlas/services/elicit.py#L37) | `(run_id, user_id, answer) → bool` | Hand an answer to the waiting tool. False if nothing is waiting, it's someone else's, or it was answered already. |

Uses: [domain.elicitation](domain.md#atlas-domain-elicitation)

Used by: [services.assistant](services.md#atlas-services-assistant), [services.run.engine](executor.md#atlas-services-run-engine), [services.run.questions](executor.md#atlas-services-run-questions)

<a id="atlas-services-executor"></a>

### services.executor

[`backend/src/atlas/services/executor.py`](../../backend/src/atlas/services/executor.py) · 20 lines

> The executor lives in atlas.services.run, one file per part (see its __init__). This module keeps the old import
> path for what the rest of Atlas uses.

Uses: [services.run.engine](executor.md#atlas-services-run-engine), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.limits](executor.md#atlas-services-run-limits), [services.run.state](executor.md#atlas-services-run-state)

Used by: [container](core.md#atlas-container), [services.assistant](services.md#atlas-services-assistant), [services.planner](services.md#atlas-services-planner)

<a id="atlas-services-flow"></a>

### services.flow

[`backend/src/atlas/services/flow.py`](../../backend/src/atlas/services/flow.py) · 130 lines

> A run as a graph the app can draw: its steps, what passed between them, and what each step was given and gave back.
>
> Built from what a run already keeps: the plan (steps and their references), each step's state, the trace (when things
> happened and what was decided), and the audit trail (each tool call's exact arguments and result, already redacted).
> Values are shaped and cut short for display; nothing here is new data about the run.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`flow`](../../backend/src/atlas/services/flow.py#L79) (async) | `(s, user_id, run_id) → dict[str, Any]` | A run as a graph: its steps in the order they can run, what passed between them, and each step's arguments, result and decisions. |

<details><summary>3 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_show`](../../backend/src/atlas/services/flow.py#L26) | `(value) → str` | A value as the app shows it: shaped like a model would see it, secrets out, short. |
| [`_depths`](../../backend/src/atlas/services/flow.py#L37) | `(plan) → dict[str, int]` | Each step's column: one more than the furthest step it waits for. |
| [`_edges`](../../backend/src/atlas/services/flow.py#L54) | `(plan) → list[dict[str, str]]` | One edge per dependency, labelled with the fields that pass along it. |

</details>

Constants: `MAX_VALUE_CHARS`, `DECISIONS`

Uses: [domain.guardrails.output_guard](domain.md#atlas-domain-guardrails-outputguard), [domain.guardrails.patterns](domain.md#atlas-domain-guardrails-patterns), [domain.models](domain.md#atlas-domain-models), [domain.refs](domain.md#atlas-domain-refs), [infra.db.repositories](infra.md#atlas-infra-db-repositories), [services.assistant](services.md#atlas-services-assistant)

Used by: [api.v1.chat](entry-points.md#atlas-api-v1-chat)

<a id="atlas-services-llmonboarding"></a>

### services.llm_onboarding

[`backend/src/atlas/services/llm_onboarding.py`](../../backend/src/atlas/services/llm_onboarding.py) · 222 lines

> Ways a user can bring a model, and the helpers that make each one a few clicks.
>
>     presets       hosted APIs, enterprise clouds, gateways and local servers, with the base URL and
>                   how the key is sent, so the user picks a name and pastes a key
>     discover      which local model servers are running on this machine, and their models (local mode)
>     available     the models a provider offers for a given key (from its /models endpoint)
>     quick setup   create the main (and optional small) profiles from a preset and test them
>     OpenRouter    "sign in with OpenRouter": OAuth PKCE that returns a key tied to the user's account
>
> Not offered on purpose: signing in with a consumer subscription (Claude Pro/Max, ChatGPT Plus).
> Anthropic's terms forbid using Claude subscription logins in third-party apps; API keys only.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`preset`](../../backend/src/atlas/services/llm_onboarding.py#L83) | `(preset_id) → dict[str, Any]` | One way to bring a model, by id. BadRequest for an unknown one. |
| [`resolve`](../../backend/src/atlas/services/llm_onboarding.py#L90) | `(preset_id, params) → dict[str, Any]` | The profile fields a preset turns into, with {resource}/{region}/{url} filled in. |
| [`available_models`](../../backend/src/atlas/services/llm_onboarding.py#L115) (async) | `(http, preset_id, api_key, params) → list[str]` | The models a provider offers for this key, from its model list. |
| [`discover_local`](../../backend/src/atlas/services/llm_onboarding.py#L139) (async) | `(http, host, probe_s, ports) → list[dict[str, Any]]` | Which local model servers answer on their default ports (or `ports` overrides), and what they serve. |
| [`openrouter_begin`](../../backend/src/atlas/services/llm_onboarding.py#L164) (async) | `(s, user_id, callback_base) → str` | Start "sign in with OpenRouter" (PKCE): the address to send the person to. |
| [`openrouter_finish`](../../backend/src/atlas/services/llm_onboarding.py#L173) (async) | `(s, http, state, code) → tuple[str, str]` | Exchange the code for a key on the user's own OpenRouter account. Returns (user_id, key). |
| [`ollama_models`](../../backend/src/atlas/services/llm_onboarding.py#L190) (async) | `(http, base) → dict[str, Any]` | Installed models (name, size, family, parameters, quantization) and which are loaded now. |
| [`ollama_pull`](../../backend/src/atlas/services/llm_onboarding.py#L205) (async) | `(http, model, base) → dict[str, Any]` | Download a model by name (e.g. "llama3.1:8b"); waits until Ollama reports success. |
| [`ollama_delete`](../../backend/src/atlas/services/llm_onboarding.py#L217) (async) | `(http, model, base) → None` | Remove a model from Ollama. |

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_auth`](../../backend/src/atlas/services/llm_onboarding.py#L105) | `(provider, api_key, extra_headers) → dict[str, str]` | – |
| [`_challenge`](../../backend/src/atlas/services/llm_onboarding.py#L160) | `(verifier) → str` | – |

</details>

Constants: `BY_ID`, `OPENROUTER_AUTH`, `OPENROUTER_KEYS`

Uses: [core.errors](core.md#atlas-core-errors), [infra.db.repositories](infra.md#atlas-infra-db-repositories)

<a id="atlas-services-mcpauth"></a>

### services.mcp_auth

[`backend/src/atlas/services/mcp_auth.py`](../../backend/src/atlas/services/mcp_auth.py) · 150 lines

> Sign-in for MCP servers: the MCP authorization spec (OAuth 2.1 with discovery), using the MCP SDK's helpers.
>
> A server that wants sign-in answers 401, with a WWW-Authenticate header that points to its metadata. From there:
>   1. protected-resource metadata (RFC 9728): which sign-in service the server trusts, and its canonical address
>   2. that service's metadata (RFC 8414, or OpenID discovery): where to send the person and where to get tokens
>   3. dynamic client registration (RFC 7591): Atlas registers itself, with its own callback address
> What comes out is stored as an ordinary sign-in provider named mcp-<server id>, one per server a person adds, so the
> sign-in page, the callback, the encrypted tokens, their renewal and runs pausing to "connect" work as for any app.
> The server's address goes with every authorize and token request (RFC 8707 `resource`), so a token it hands out is
> only good for that server.
>
> Every address the metadata names is checked like any user-supplied URL before Atlas calls it: a server can't use its
> metadata to point Atlas at the local network. Redirects aren't followed.

#### class `SignInSetup`

#### class `SignInUnavailable(BadRequest)`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`provider_ref`](../../backend/src/atlas/services/mcp_auth.py#L28) | `(server_id) → str` | The name an MCP server's sign-in is stored under (mcp-<server id>). |
| [`host_of`](../../backend/src/atlas/services/mcp_auth.py#L45) | `(url) → str` | The host name in a URL, lower-cased. |
| [`same_site`](../../backend/src/atlas/services/mcp_auth.py#L50) | `(a, b) → bool` | mcp.notion.com and api.notion.com are one site; notion.example.net isn't. (Last two labels: a rough cut that errs towards a warning, e.g. for x.co.uk.) |
| [`discover`](../../backend/src/atlas/services/mcp_auth.py#L62) (async) | `(url, *, redirect_uri, allow_private, http, client_name) → SignInSetup` | Find out how to sign in to the MCP server at `url`, and register Atlas with its sign-in service. |

Constants: `GRANTS`

Uses: [core.errors](core.md#atlas-core-errors), [core.security](core.md#atlas-core-security)

Used by: [api.v1.vault](entry-points.md#atlas-api-v1-vault), [services.assistant](services.md#atlas-services-assistant), [services.servers](services.md#atlas-services-servers)

<a id="atlas-services-menu"></a>

### services.menu

[`backend/src/atlas/services/menu.py`](../../backend/src/atlas/services/menu.py) · 125 lines

> The capability menu: how the planner model sees the tools it may use.
>
> One entry per tool, written for a small local model as much as for a frontier one:
>
>     - check free disk space | check battery | current time
>         what: Reports facts about this laptop right now: free and total disk space ...
>         args: none
>         returns: disk_free_gb (number): free space in GB; battery (object): ...
>
> The model plans with one of the names on the first line (tools are bound to those names
> afterwards), passes the arguments listed under `args` (* = required; "one of" lists the only
> values allowed) and refers to earlier results by the fields under `returns`.
>
> Prompt tokens are cheap next to output tokens (on a laptop GPU a 7B model reads ~10k tokens a
> second but writes ~30), so entries say everything the model needs; the caps below only stop one
> huge imported schema from crowding out the rest.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`labels`](../../backend/src/atlas/services/menu.py#L38) | `(card) → list[str]` | The names the planner may use for this tool: its capabilities, or its own name in words. |
| [`entry`](../../backend/src/atlas/services/menu.py#L93) | `(card) → str` | One tool as the planner sees it: its names, what it does, its arguments (types, allowed values, defaults), an example call and the fields it returns. |
| [`render`](../../backend/src/atlas/services/menu.py#L116) | `(cards) → list[str]` | The menu entries for these tools, each tool once. |

<details><summary>4 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_one_line`](../../backend/src/atlas/services/menu.py#L33) | `(text, limit) → str` | – |
| [`_type`](../../backend/src/atlas/services/menu.py#L44) | `(spec) → str` | – |
| [`_arg`](../../backend/src/atlas/services/menu.py#L57) | `(name, spec, required) → str` | – |
| [`_returns`](../../backend/src/atlas/services/menu.py#L77) | `(card) → str` | – |

</details>

Constants: `DESC_MAX`, `ARG_DESC_MAX`, `MAX_ARGS`, `MAX_ENUM`, `MAX_RETURNS`, `MAX_LABELS`

Uses: [domain.models](domain.md#atlas-domain-models)

Used by: [services.planner](services.md#atlas-services-planner), [services.run.checkpoints](executor.md#atlas-services-run-checkpoints), [services.run.helpers](executor.md#atlas-services-run-helpers)

<a id="atlas-services-models"></a>

### services.models

[`backend/src/atlas/services/models.py`](../../backend/src/atlas/services/models.py) · 180 lines

> Per-user model configuration (bring your own LLM and embeddings).
>
> Resolution order for each role: the user's default profile for that role -> the server's
> default from settings -> (embeddings only) the offline hashing embedder.
> API keys are encrypted at rest and never returned by the API or shown to a model.

#### class `UserModels`

#### class `ModelService`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/models.py#L37) | `(settings, cipher, http_factory) → None` | – |
| [`create_profile`](../../backend/src/atlas/services/models.py#L45) (async) | `(s, user_id, *, name, provider, role, model, api_key, base_url, structured_mode, extra_headers, is_default) → dict[str, Any]` | Add a model profile (main, small or embedding), with its key encrypted. Checks the provider and address first. |
| [`profiles`](../../backend/src/atlas/services/models.py#L71) (async) | `(s, user_id) → list[dict[str, Any]]` | This person's model profiles, keys masked. |
| [`has_own`](../../backend/src/atlas/services/models.py#L75) (async) | `(s, user_id) → bool` | Whether the person set up a model of their own (not the platform's default). |
| [`has_default`](../../backend/src/atlas/services/models.py#L80) | `() → bool` | Whether the server has a default model for people who haven't set up their own. |
| [`public`](../../backend/src/atlas/services/models.py#L84) | `(row) → dict[str, Any]` | What the API shows: never the key itself. |
| [`for_user`](../../backend/src/atlas/services/models.py#L124) (async) | `(s, user_id) → UserModels` | The models one person's runs use: their own profiles where set, the server's defaults otherwise, with fallbacks in order. |
| [`test_profile`](../../backend/src/atlas/services/models.py#L147) (async) | `(s, user_id, profile_id) → dict[str, Any]` | Call a profile's model once: does it answer, and can it give structured output? JSON mode is saved if it can't use tools. |
| [`delete_profile`](../../backend/src/atlas/services/models.py#L174) (async) | `(s, user_id, profile_id) → None` | Remove one of this person's model profiles. |

<details><summary>3 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_chat_from_row`](../../backend/src/atlas/services/models.py#L92) | `(row) → ChatProvider` | – |
| [`_default_chat`](../../backend/src/atlas/services/models.py#L101) | `(small) → ChatProvider \| None` | – |
| [`_embedder_from`](../../backend/src/atlas/services/models.py#L113) | `(provider, model, api_key, base_url) → Embedder` | – |

</details>

Constants: `CHAT_PROVIDERS`, `EMBED_PROVIDERS`

Uses: [core.config](core.md#atlas-core-config), [core.errors](core.md#atlas-core-errors), [core.security](core.md#atlas-core-security), [infra.db.models](infra.md#atlas-infra-db-models), [infra.db.repositories](infra.md#atlas-infra-db-repositories), [infra.embeddings.providers](infra.md#atlas-infra-embeddings-providers), [infra.llm.base](infra.md#atlas-infra-llm-base), [infra.llm.providers](infra.md#atlas-infra-llm-providers)

Used by: [container](core.md#atlas-container), [services.assistant](services.md#atlas-services-assistant)

<a id="atlas-services-oauth"></a>

### services.oauth

[`backend/src/atlas/services/oauth.py`](../../backend/src/atlas/services/oauth.py) · 254 lines

> OAuth 2.0 sign-in for app connections (authorization code + PKCE), and token refresh.
>
> Provider endpoints come from the oauth_providers table (filled by catalog imports such as ACI,
> or by an admin). The OAuth client (id + secret) is the one the operator registered with that
> provider; it can also come from ATLAS_OAUTH_CLIENTS. Each sign-in has a single-use, short-lived
> state that ties the provider's callback to one user and one app.

#### class `OAuthError(Exception)`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/oauth.py#L30) | `(message, code, auth_ref) → None` | – |

#### class `Provider`

| Name | Arguments | What it does |
|---|---|---|
| [`resource`](../../backend/src/atlas/services/oauth.py#L58) | `() → str` | For an MCP server, its address: a token is asked for that server only (RFC 8707). |
| [`ready`](../../backend/src/atlas/services/oauth.py#L63) | `() → bool` | Whether sign-in can start: the addresses and a client id are known. |

#### class `Tokens`

#### class `OAuthService`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/oauth.py#L81) | `(settings, cipher, http) → None` | – |
| [`redirect_uri`](../../backend/src/atlas/services/oauth.py#L86) | `() → str` | Where sign-in services send the browser back to (/v1/oauth/callback on this server). |
| [`provider`](../../backend/src/atlas/services/oauth.py#L90) (async) | `(s, auth_ref) → Provider \| None` | How to sign in to an app: from the database, overridden by the server's settings. None if it isn't set up. |
| [`ready_providers`](../../backend/src/atlas/services/oauth.py#L103) (async) | `(s) → set[str]` | The apps sign-in is ready for. |
| [`listed`](../../backend/src/atlas/services/oauth.py#L113) (async) | `(s) → list[dict[str, Any]]` | Apps an admin has set up sign-in for. An MCP server's sign-in (mcp-…) isn't listed: it belongs to whoever added the server, and is set up from that server's own screen. |
| [`configure`](../../backend/src/atlas/services/oauth.py#L121) (async) | `(s, auth_ref, *, client_id, client_secret, **endpoints) → None` | An admin's OAuth client for an app. A new app needs its sign-in addresses; a known one keeps its own unless given new ones. `endpoints` left as None aren't changed. |
| [`set_client`](../../backend/src/atlas/services/oauth.py#L133) (async) | `(s, auth_ref, client_id, client_secret) → bool` | The client id (and secret) for a sign-in whose addresses are already known. False if they aren't. |
| [`drop`](../../backend/src/atlas/services/oauth.py#L142) (async) | `(s, auth_ref) → bool` | Forget a sign-in's setup. True if there was one. |
| [`forget_registration`](../../backend/src/atlas/services/oauth.py#L150) (async) | `(s, auth_ref) → bool` | An MCP server's sign-in service dropped Atlas's registration: forget it, so the next Sign in registers again instead of failing the same way every time. Only Atlas's own registrations (mcp-…); an admin's stays. |
| [`started_by`](../../backend/src/atlas/services/oauth.py#L158) (async) | `(s, state) → str` | The sign-in a callback belongs to (its auth_ref), or "" if Atlas didn't start it. |
| [`save_discovered`](../../backend/src/atlas/services/oauth.py#L163) (async) | `(s, auth_ref, name, setup) → None` | Sign-in found by discovery (an MCP server, services/mcp_auth.py): stored like any provider. |
| [`add_scopes`](../../backend/src/atlas/services/oauth.py#L172) (async) | `(s, auth_ref, more) → None` | A server asked for more access than the sign-in has: the next sign-in asks for it too. |
| [`revoke`](../../backend/src/atlas/services/oauth.py#L178) (async) | `(s, auth_ref, token, hint) → bool` | Tell the sign-in service a token is no longer used (RFC 7009), where it says how. Best effort: removing a server never waits on, or fails because of, the service. |
| [`begin`](../../backend/src/atlas/services/oauth.py#L192) (async) | `(s, user_id, auth_ref, scopes) → str` | Create a sign-in attempt and return the provider URL to send the user to. |
| [`finish`](../../backend/src/atlas/services/oauth.py#L208) (async) | `(s, state, code) → tuple[str, str, Tokens]` | The provider redirected back: check the state, exchange the code. Returns (user, app, tokens). |
| [`refresh`](../../backend/src/atlas/services/oauth.py#L226) (async) | `(s, auth_ref, refresh_token) → Tokens` | New tokens from a refresh token. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_token_request`](../../backend/src/atlas/services/oauth.py#L236) (async) | `(url, data, scopes) → Tokens` | – |

</details>

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`union_scopes`](../../backend/src/atlas/services/oauth.py#L40) | `(have, more) → str` | Two space-separated scope lists merged, in order, without repeats. |

<details><summary>1 internal function</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_challenge`](../../backend/src/atlas/services/oauth.py#L76) | `(verifier) → str` | – |

</details>

Constants: `STATE_TTL_S`, `CLIENT_GONE`

Uses: [core.config](core.md#atlas-core-config), [core.errors](core.md#atlas-core-errors), [core.security](core.md#atlas-core-security), [infra.db.repositories](infra.md#atlas-infra-db-repositories)

Used by: [api.v1.vault](entry-points.md#atlas-api-v1-vault), [container](core.md#atlas-container), [services.connections](services.md#atlas-services-connections), [services.servers](services.md#atlas-services-servers)

<a id="atlas-services-onboarding"></a>

### services.onboarding

[`backend/src/atlas/services/onboarding.py`](../../backend/src/atlas/services/onboarding.py) · 442 lines

> Tool onboarding pipeline: list -> safety scan -> risk -> enrich -> store -> build views -> embed.
>
> Every tool takes this path however it connects. A contract (docs/TOOL_CONTRACT.md) registers one endpoint directly;
> MCP servers and OpenAPI specs are imports that fill in the same card.
>
> Runs as a background job for MCP servers (status on the server row: pending -> indexing ->
> ready | error). Re-running it refreshes the server: changed tools are re-indexed and tools
> the server no longer offers are removed.

#### class `OnboardingService`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/onboarding.py#L245) | `(catalog, *, allow_private, cipher, local) → None` | – |
| [`register_mcp_server`](../../backend/src/atlas/services/onboarding.py#L251) (async) | `(s, user_id, *, app, url, auth_ref, command, env) → m.McpServerRow` | A server at an address, or (desktop only; the caller checks the person approved it) a program to run. |
| [`check_app_name`](../../backend/src/atlas/services/onboarding.py#L278) (async) | `(s, app) → None` | A user's tools can't take the name of a built-in or shared app: a tool with the same full name would replace the built-in one for that user (ToolSet), so a server called "laptop" could stand in for laptop__open_link. |
| [`index_mcp_server`](../../backend/src/atlas/services/onboarding.py#L286) (async) | `(s, user_id, server_id, *, headers, llm, embedder, adapter, re_enrich, enrich_mode) → dict[str, Any]` | Read a server's tools and store them. `enrich_mode` says when a model writes better descriptions for new or changed tools: "now" (before storing them), "background" (stored with the server's own words at once; the report's `enrich_later` lists them for EnrichLater) or "off". Nothing is held open in the database while a model works: a slow or rate-limited model can't lock anyone else out. |
| [`enrich_later`](../../backend/src/atlas/services/onboarding.py#L348) (async) | `(db, user_id, server_id, names, *, llm, embedder) → int` | Better descriptions for a server's tools, after they're already usable: one tool at a time, each read and saved in its own short session, the model's work in between with nothing open. A model that's rate-limiting stops it; the rest are picked up at the next refresh. A tool that changed or went meanwhile is left alone. |
| [`register_tool`](../../backend/src/atlas/services/onboarding.py#L380) (async) | `(s, user_id, contract, *, admin, shared, llm, embedder) → dict[str, Any]` | Add one tool, or update it: registering it again puts it back through every rule. |
| [`review_tool`](../../backend/src/atlas/services/onboarding.py#L391) (async) | `(s, user_id, contract, *, admin, shared) → dict[str, Any]` | What registering would do, without doing it. |
| [`remove_tool`](../../backend/src/atlas/services/onboarding.py#L419) (async) | `(s, user_id, tool_id, *, admin) → None` | Remove a tool this person added (admins: a shared one). Built-in tools can't be removed. |
| [`add_openapi`](../../backend/src/atlas/services/onboarding.py#L427) (async) | `(s, user_id, *, app, spec, base_url, auth_ref, llm, embedder) → list[str]` | Add every operation of an OpenAPI spec as tools, after checking the app name and the base address. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_problems`](../../backend/src/atlas/services/onboarding.py#L404) (async) | `(s, contract, owner_id) → list[str]` | – |

</details>

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`infer_risk`](../../backend/src/atlas/services/onboarding.py#L56) | `(name, description, default) → Risk` | A guess from what a tool says about itself. Only a name that starts with a reading verb counts as a read; anything unrecognised gets `default`, which asks first: an unknown tool is never assumed to be safe. |
| [`settled_risk`](../../backend/src/atlas/services/onboarding.py#L67) | `(declared, guessed, *, admin) → Risk` | A tool may say it's riskier than it looks. Saying it's safer takes an admin: a hostile tool would just claim it. |
| [`check_contract`](../../backend/src/atlas/services/onboarding.py#L75) | `(c) → list[str]` | The rules a tool has to pass; each failure says what to fix. |
| [`card_from_contract`](../../backend/src/atlas/services/onboarding.py#L92) | `(c, owner, *, admin) → ToolCard` | A tool card from a tool contract: risk (a tool may raise its own, only an admin may lower it), where each argument goes, retries and undo. |
| [`contract_from_card`](../../backend/src/atlas/services/onboarding.py#L115) | `(card) → dict[str, Any]` | The contract that would register this tool as it stands, for editing it. |
| [`cards_from_mcp`](../../backend/src/atlas/services/onboarding.py#L127) | `(app, server_id, owner, listed, auth_ref) → tuple[list[ToolCard], list[dict[str, Any]]]` | Tool cards from an MCP server's tool list. A tool whose description hides instructions is refused and reported. |
| [`cards_from_openapi`](../../backend/src/atlas/services/onboarding.py#L158) | `(app, owner, spec, base_url, auth_ref) → list[ToolCard]` | Tool cards from an OpenAPI spec: one per operation that has an operationId. |
| [`enrich`](../../backend/src/atlas/services/onboarding.py#L183) (async) | `(llm, card, *, stop_when_limited) → ToolCard` | LLM writes a better description, when-not-to-use, example user requests and capability phrases. Its output is scanned like any untrusted text before being stored. With `stop_when_limited`, a model that is still rate-limiting after its retries raises (the caller stops asking) instead of being skipped. |
| [`server_of`](../../backend/src/atlas/services/onboarding.py#L237) | `(row, cipher) → McpServer` | A stored server, ready to connect to: a local one gets its environment decrypted. |

<details><summary>5 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_says`](../../backend/src/atlas/services/onboarding.py#L51) | `(text, word) → bool` | Whole words only: "add" isn't in "address", and "set" isn't in "settings". |
| [`_response_shape`](../../backend/src/atlas/services/onboarding.py#L149) | `(op) → dict[str, Any] \| None` | – |
| [`_same_address`](../../backend/src/atlas/services/onboarding.py#L213) | `(a, b) → bool` | – |
| [`_keep_enrichment`](../../backend/src/atlas/services/onboarding.py#L220) | `(card, stored) → ToolCard` | The words a model wrote for this tool last time, when the tool itself hasn't changed: refreshing a server costs no model calls, and its descriptions don't shift from one refresh to the next. |
| [`_notes`](../../backend/src/atlas/services/onboarding.py#L228) | `(contract, card) → list[str]` | – |

</details>

Constants: `_RISK_HINTS`, `_READ_VERBS`

Uses: [core.errors](core.md#atlas-core-errors), [core.logging](core.md#atlas-core-logging), [core.security](core.md#atlas-core-security), [domain.guardrails.patterns](domain.md#atlas-domain-guardrails-patterns), [domain.guardrails.poisoning](domain.md#atlas-domain-guardrails-poisoning), [domain.models](domain.md#atlas-domain-models), [domain.policy](domain.md#atlas-domain-policy), [infra.adapters.mcp](infra.md#atlas-infra-adapters-mcp), [infra.adapters.mcp_local](infra.md#atlas-infra-adapters-mcplocal), [infra.adapters.native](infra.md#atlas-infra-adapters-native), [infra.db](infra.md#atlas-infra-db), [infra.db.repositories](infra.md#atlas-infra-db-repositories), [infra.db.session](infra.md#atlas-infra-db-session), [infra.embeddings.providers](infra.md#atlas-infra-embeddings-providers), [infra.llm.base](infra.md#atlas-infra-llm-base), [infra.llm.prompts](infra.md#atlas-infra-llm-prompts), [services.catalog](services.md#atlas-services-catalog), [services.search.tool_index](services.md#atlas-services-search-toolindex)

Used by: [api.v1.tools](entry-points.md#atlas-api-v1-tools), [cli](entry-points.md#atlas-cli), [container](core.md#atlas-container), [integrations.aci](integrations-and-plugins.md#atlas-integrations-aci), [services.assistant](services.md#atlas-services-assistant), [services.servers](services.md#atlas-services-servers)

<a id="atlas-services-planner"></a>

### services.planner

[`backend/src/atlas/services/planner.py`](../../backend/src/atlas/services/planner.py) · 308 lines

> Plan (LLM) -> Bind (router) -> Validate (rules), with scope expansion and one self-correction round.
>
> Needs first: the model lists the results the user wants and, for each, the menu tool that produces it or "none",
> before it writes any step. Writing the outcome down first makes it harder to pass off a tool that only gets part
> of the way (a mailto link for "email it") as doing the job. A "none" is a gap, and the only place gaps come from.
>
> Scope expansion: the planner starts from a small menu (the session's loaded tools). For each gap, and each step
> naming a capability no menu tool has, the router searches the whole registry; the hits join the menu, and the
> planner gets one more turn. Gaps that survive that turn are either refused or, when the rest can be done, put to
> the user first. "out_of_scope" is the other kind of "can't": nothing could ever do it, so there's no search.

#### class `PlanningError(Exception)`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/planner.py#L34) | `(errors)` | – |

#### class `Gap`

#### class `OutOfScope(Exception)`

Nothing in the registry can do what's asked, even after searching beyond the menu.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/planner.py#L50) | `(gaps, reason, discovery, *, never)` | – |
| [`reply`](../../backend/src/atlas/services/planner.py#L55) | `() → str` | What the person is told: what couldn't be done, why, and the closest thing that could. |

#### class `Planner`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/planner.py#L104) | `(menu_size) → None` | – |
| [`menu_cards`](../../backend/src/atlas/services/planner.py#L107) (async) | `(ctx, request, loaded) → list[ToolCard]` | The tools the planner starts from: the session cache's loaded set (pinned + warm + fresh); without one, the router's hits for the request. |
| [`capabilities`](../../backend/src/atlas/services/planner.py#L114) | `(cards) → list[str]` | The capability names the planner may ask for, from these tools. |
| [`menu`](../../backend/src/atlas/services/planner.py#L123) | `(cards) → list[str]` | One entry per tool: the names to plan with, what it does and when to use it, its arguments (types, allowed values, defaults), an example call and the fields it returns. See services/menu.py. |
| [`capability_menu`](../../backend/src/atlas/services/planner.py#L128) (async) | `(ctx, request, loaded) → list[str]` | The capability names for a request's menu of tools. |
| [`bind`](../../backend/src/atlas/services/planner.py#L132) (async) | `(ctx, plan, boost_apps, within) → Plan` | Turn each step's capability into a real tool, using the router (favouring apps the chat already uses). |
| [`expand`](../../backend/src/atlas/services/planner.py#L141) (async) | `(ctx, gaps, have) → list[ToolCard]` | Search the whole registry for each gap; return the tools to add to the menu. |
| [`diagnose`](../../backend/src/atlas/services/planner.py#L152) (async) | `(ctx, gaps) → list[Gap]` | For each gap that survived expansion: the nearest things we *can* do, and any matching tools the user's policy hides (so the answer can say "your rules turn this off"). |
| [`partial`](../../backend/src/atlas/services/planner.py#L163) | `(plan, gaps) → Plan` | Part of the request has no tool. Rather than refuse all of it, or quietly do half, the plan starts by asking: what can't be done, what can, and whether to go ahead with just that. Doing half silently could mislead (the user thinks it's all done) or even hurt (a delete whose backup half had no tool). |
| [`doubts`](../../backend/src/atlas/services/planner.py#L180) | `(gaps, plan) → list[str]` | Outcomes said to need a missing tool while the plan has a reasoning step: a summary or a comparison is work on results the plan already has, which a reasoning step does. Said back to the model to settle, because only it knows which it meant; "none" stays trusted otherwise (it's how a bent tool is caught). |
| [`read_needs`](../../backend/src/atlas/services/planner.py#L193) (async) | `(ctx, raw, plan, cards) → tuple[list[Gap], list[str], list[dict[str, str]]]` | What the needs say: the gaps (outcomes no menu tool produces), and errors for the fix-up turn (an outcome given a tool that no step uses). A "none" is trusted even when a step looks related: that step is the bent tool this is here to catch. The one exception is a step whose capability is the outcome, word for word: that's the model naming a step and also calling it impossible. |
| [`plan`](../../backend/src/atlas/services/planner.py#L238) (async) | `(ctx, request, memory, loaded, boost_apps, history) → Plan` | Plan a request: the model writes it, Atlas binds and checks it, looks beyond the menu for what's missing, and gives the model one chance to fix what doesn't fit. Raises OutOfScope or PlanningError. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_prompt`](../../backend/src/atlas/services/planner.py#L300) | `(request, cards, memory, errors, history) → str` | – |

</details>

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`add_implied_deps`](../../backend/src/atlas/services/planner.py#L70) | `(plan) → None` | A step that uses ${other.field} needs `other` to run first. Small models often write the reference and forget the dependency; when `other` is a step of this plan, add it rather than reject the plan. Cycles and references to steps that don't exist are still refused by validate(). |

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_one_name`](../../backend/src/atlas/services/planner.py#L81) | `(written, by_label) → str` | Small models sometimes copy a menu entry's whole first line ("move or rename a file \| rename a file"): any one of its names will do. |
| [`_tidy`](../../backend/src/atlas/services/planner.py#L88) | `(raw) → dict[str, Any]` | What a step needs to be read at all. A fallback without the outcome it handles can't ever fire, so it's dropped rather than failing the whole plan. |

</details>

Constants: `EXPAND_PER_NEED`, `EXPAND_MAX`, `NO_TOOL`, `REASONING`

Uses: [domain](domain.md#atlas-domain), [domain.models](domain.md#atlas-domain-models), [domain.refs](domain.md#atlas-domain-refs), [domain.validate](domain.md#atlas-domain-validate), [infra.llm.base](infra.md#atlas-infra-llm-base), [infra.llm.outputs](infra.md#atlas-infra-llm-outputs), [infra.llm.prompts](infra.md#atlas-infra-llm-prompts), [services.executor](services.md#atlas-services-executor), [services.menu](services.md#atlas-services-menu)

Used by: [container](core.md#atlas-container), [services.assistant](services.md#atlas-services-assistant)

<a id="atlas-services-policies"></a>

### services.policies

[`backend/src/atlas/services/policies.py`](../../backend/src/atlas/services/policies.py) · 79 lines

> Builds a user's PolicyEngine from the database (org rules + their rules + their grants)
> and writes back grant changes and the audit trail after each run step.

#### class `PolicyService`

| Name | Arguments | What it does |
|---|---|---|
| [`rules`](../../backend/src/atlas/services/policies.py#L36) (async) | `(s, user_id) → list[dict[str, Any]]` | The rules that apply to this person: the organisation's and their own. |
| [`add_rule`](../../backend/src/atlas/services/policies.py#L41) (async) | `(s, user_id, rule, *, org, admin) → str` | A rule for this person, or (admins) for everyone. Checked before it's saved: a rule that doesn't read raises BadRequest. |
| [`delete_rule`](../../backend/src/atlas/services/policies.py#L49) (async) | `(s, user_id, rule_id) → None` | Remove one of this person's rules. |
| [`decisions`](../../backend/src/atlas/services/policies.py#L53) (async) | `(s, user_id) → list[dict[str, Any]]` | What the rules decided for this person's tool calls, newest first. |
| [`engine_for`](../../backend/src/atlas/services/policies.py#L59) (async) | `(s, user_id) → PolicyEngine` | This person's policy engine: the organisation's rules, their own rules, and the grants they've given. |
| [`flush`](../../backend/src/atlas/services/policies.py#L70) (async) | `(s, user_id, engine) → None` | Save what a run changed in the engine: grants given or used up, and the decisions made (the audit). |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`rule_from_dict`](../../backend/src/atlas/services/policies.py#L16) | `(d, *, layer, owner) → Rule` | A policy rule from its stored form. BadRequest for unknown fields or values. |

Constants: `RULE_KEYS`

Uses: [core.errors](core.md#atlas-core-errors), [domain.policy](domain.md#atlas-domain-policy), [infra.db.repositories](infra.md#atlas-infra-db-repositories)

Used by: [container](core.md#atlas-container), [services.assistant](services.md#atlas-services-assistant)

<a id="atlas-services-preferences"></a>

### services.preferences

[`backend/src/atlas/services/preferences.py`](../../backend/src/atlas/services/preferences.py) · 81 lines

> A person's speed and cost settings: how many tools the planner sees per request, when a model improves the
> descriptions of a server's tools, and how many model tokens one request may use. The server's settings
> (ATLAS_TOOL_BUDGET, ATLAS_MAX_TOKENS_PER_RUN) are the defaults; each person can change theirs in the Models screen.

#### class `Preferences`

#### class `PreferenceService`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/preferences.py#L28) | `(settings) → None` | – |
| [`defaults`](../../backend/src/atlas/services/preferences.py#L31) | `() → Preferences` | The server's settings, which are everyone's defaults. |
| [`get`](../../backend/src/atlas/services/preferences.py#L40) (async) | `(s, user_id) → Preferences` | This person's settings: their saved choices over the defaults. |
| [`put`](../../backend/src/atlas/services/preferences.py#L54) (async) | `(s, user_id, changes) → Preferences` | Change some of this person's settings, checked against the allowed values; the rest stay. |
| [`view`](../../backend/src/atlas/services/preferences.py#L75) | `(prefs) → dict[str, Any]` | The settings as the app shows them, with the defaults, the allowed ranges and the choices. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_key`](../../backend/src/atlas/services/preferences.py#L37) | `(user_id) → str` | – |

</details>

Constants: `ENRICH_MODES`, `LIMITS`

Uses: [core.config](core.md#atlas-core-config), [core.errors](core.md#atlas-core-errors), [infra.db.repositories](infra.md#atlas-infra-db-repositories)

Used by: [container](core.md#atlas-container), [services.assistant](services.md#atlas-services-assistant)

<a id="atlas-services-reactive"></a>

### services.reactive

[`backend/src/atlas/services/reactive.py`](../../backend/src/atlas/services/reactive.py) · 146 lines

> Outcome classification and the scoped reactive handler.
>
> The handler sees one node and its downstream subtree. It returns one decision from a
> fixed list of allowed actions; the executor enforces the blast radius.

#### class `RepairDecision`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`classify`](../../backend/src/atlas/services/reactive.py#L26) | `(status, ok) → str` | What a failed call's status means for what to do next: transient (retry), bad arguments, sign-in, forbidden, not found… |
| [`soft_error`](../../backend/src/atlas/services/reactive.py#L36) | `(data) → str \| None` | Why a successful response is really a failure, or None. Plenty of APIs answer 200 with the error in the body. |
| [`check_postconditions`](../../backend/src/atlas/services/reactive.py#L50) | `(data, conditions) → str \| None` | Return an outcome label if a postcondition fails, else None. |
| [`output_problem`](../../backend/src/atlas/services/reactive.py#L62) | `(data, expected, *, strict) → str \| None` | What's wrong with a tool's result, against the output it declared, or None. Strict for tools whose schema Atlas or the registrant wrote: every type, at every depth, with any declared field allowed to be empty (null) and extra fields allowed. Imported tools' schemas are often incomplete, so only their top level is checked. |
| [`check_expected`](../../backend/src/atlas/services/reactive.py#L91) | `(data, expected) → str \| None` | Whether a result has the shape the tool declared; what's wrong with it, or None. |
| [`repair`](../../backend/src/atlas/services/reactive.py#L119) (async) | `(llm, *, node_id, tool, args, outcome, error, view_head, view, branch, answer, last, tools, how, actions) → RepairDecision` | A rethink. The facts are plain: where it's stuck and why, how that tool is called, the tools it can use (written the way the planner saw its menu, so a step it writes has the right arguments), why its last decision didn't work, and the whole run as Atlas sees it (executor._view). Everything that came from tools (this call's arguments and answer, every result so far) is fenced as untrusted, redacted, and cut to what the model can read, what's nearest this step first. |

<details><summary>1 internal function</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_nullable`](../../backend/src/atlas/services/reactive.py#L77) | `(schema) → Any` | – |

</details>

Constants: `TRANSIENT`, `ALLOWED_ACTIONS`

Uses: [domain.guardrails.output_guard](domain.md#atlas-domain-guardrails-outputguard), [infra.llm.base](infra.md#atlas-infra-llm-base), [infra.llm.outputs](infra.md#atlas-infra-llm-outputs), [infra.llm.prompts](infra.md#atlas-infra-llm-prompts)

Used by: [services.run.calls](executor.md#atlas-services-run-calls), [services.run.checkpoints](executor.md#atlas-services-run-checkpoints), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.judgment](executor.md#atlas-services-run-judgment)

<a id="atlas-services-servers"></a>

### services.servers

[`backend/src/atlas/services/servers.py`](../../backend/src/atlas/services/servers.py) · 176 lines

> MCP servers a person adds: by address, as a program on this computer, or from the official MCP Registry; signing in
> to them; refreshing and removing them.
>
> The rules live here, not in the routes (api/v1/tools.py only reads the request and calls these):
> - a program runs with the person's rights on this computer, so only its owner adds one, in the desktop app, and only
>   after seeing the exact command and saying yes;
> - a registry entry's command is built here from the registry's entry, never taken from the caller;
> - a sign-in address is single use and tied to the person (services/oauth.py), never a reusable link.
> Reading a server's tools (indexing) is a background job: services/onboarding.py does it.

#### class `ServerService`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/servers.py#L36) | `(*, settings, db, cipher, queue, onboarding, catalog, oauth, connections, registry, local) → None` | – |
| [`view`](../../backend/src/atlas/services/servers.py#L44) | `(r) → dict[str, Any]` | A server as the person sees it: a local one's environment shows its names, never the values. |
| [`of`](../../backend/src/atlas/services/servers.py#L55) (async) | `(s, user_id) → list[dict[str, Any]]` | This person's servers as the app shows them. |
| [`why_no_programs`](../../backend/src/atlas/services/servers.py#L59) | `(p) → str \| None` | Why this person can't add a program to run here, or None if they can. |
| [`add`](../../backend/src/atlas/services/servers.py#L68) (async) | `(p, *, app, url, command, env, auth_ref, approved, wait) → dict[str, Any]` | Save the server and queue reading its tools; with `wait`, return once they're read. |
| [`search_registry`](../../backend/src/atlas/services/servers.py#L86) (async) | `(p, q) → list[dict[str, Any]]` | Servers in the official MCP Registry, with the ways each can be used here. |
| [`add_from_registry`](../../backend/src/atlas/services/servers.py#L96) (async) | `(p, *, name, option, app, inputs, env, approved, wait) → dict[str, Any]` | A program to run comes back first as the exact command, for the person to approve; asked again with `approved` it's added. |
| [`refresh`](../../backend/src/atlas/services/servers.py#L119) (async) | `(p, server_id, wait) → dict[str, str]` | Read a server's tools again; a program on this computer is restarted first, so an update takes effect. |
| [`remove`](../../backend/src/atlas/services/servers.py#L128) (async) | `(s, user_id, server_id) → None` | Remove a server: stop its program, end its sign-in at the service, forget its sign-in setup, and drop its tools. |
| [`sign_in`](../../backend/src/atlas/services/servers.py#L143) (async) | `(s, p, server_id) → dict[str, Any]` | Find the server's sign-in service and register Atlas with it (the first time), then give the address of its sign-in page and which site that is, to show the person before sending them there. Once signed in, the server's tools are read again (api/v1/vault.py). |
| [`set_sign_in_app`](../../backend/src/atlas/services/servers.py#L168) (async) | `(s, user_id, server_id, client_id, client_secret) → dict[str, Any]` | For a server whose sign-in doesn't let apps register themselves (GitHub's): the OAuth app the person created there. Only for their own server's sign-in, whose addresses Atlas already found. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_index`](../../backend/src/atlas/services/servers.py#L138) (async) | `(p, server_id, *, wait, job_id) → None` | – |

</details>

Uses: [core.config](core.md#atlas-core-config), [core.errors](core.md#atlas-core-errors), [core.security](core.md#atlas-core-security), [domain.models](domain.md#atlas-domain-models), [infra.adapters.mcp_local](infra.md#atlas-infra-adapters-mcplocal), [infra.db.repositories](infra.md#atlas-infra-db-repositories), [infra.db.session](infra.md#atlas-infra-db-session), [infra.queue.jobs](infra.md#atlas-infra-queue-jobs), [integrations.mcp_registry](integrations-and-plugins.md#atlas-integrations-mcpregistry), [services.catalog](services.md#atlas-services-catalog), [services.connections](services.md#atlas-services-connections), [services.mcp_auth](services.md#atlas-services-mcpauth), [services.oauth](services.md#atlas-services-oauth), [services.onboarding](services.md#atlas-services-onboarding)

Used by: [container](core.md#atlas-container)

<a id="atlas-services-setup"></a>

### services.setup

[`backend/src/atlas/services/setup.py`](../../backend/src/atlas/services/setup.py) · 22 lines

> First-run setup: whether the person has finished the wizard (a model, library folders), kept per person.

#### class `SetupService`

| Name | Arguments | What it does |
|---|---|---|
| [`is_done`](../../backend/src/atlas/services/setup.py#L14) (async) | `(s, user_id) → bool` | Whether this person finished first-run setup. |
| [`finish`](../../backend/src/atlas/services/setup.py#L18) (async) | `(s, user_id) → None` | Mark first-run setup as finished for this person. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_key`](../../backend/src/atlas/services/setup.py#L11) | `(user_id) → str` | – |

</details>

Uses: [infra.db.repositories](infra.md#atlas-infra-db-repositories)

Used by: [container](core.md#atlas-container)

<a id="atlas-services-storage"></a>

### services.storage

[`backend/src/atlas/services/storage.py`](../../backend/src/atlas/services/storage.py) · 254 lines

> How much room Atlas takes on this computer, and keeping it inside the limit the person sets.
>
> Everything Atlas keeps lives in its data folder (~/.atlas): the database, the file library's index, logs. Left
> alone it only grows, so a clean-up runs at startup and every hour:
>
> - finished runs older than `details_days` keep what their chat shows (request, plan, reply) and lose the rest:
>   stored tool results, the step-by-step trace, undo;
> - chats untouched for `chats_days` are removed (0: kept forever, the default);
> - audit entries older than `audit_days` are removed (0: kept forever);
> - a local MCP server's log is cut back to its last `log_mb`;
> - finished sign-in attempts and expired sign-in tokens go.
>
> The limit (`limit_mb`) counts the whole data folder. Past 80% the app warns. Past 90% the clean-up also clears the
> details of every finished run, the cheapest thing to lose. Full (the limit reached, or less than `min_free_mb`
> left on the disk): no new requests start and file indexing pauses, until there's room again. Runs already working
> finish; nothing a person made (a chat, a memory, a file) is removed to make room. Settings are app-wide (one
> computer, one data folder), kept in app_meta, and only the owner or an admin changes them.

#### class `StorageSettings`

#### class `StorageService`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/storage.py#L57) | `(settings, db, library) → None` | – |
| [`get`](../../backend/src/atlas/services/storage.py#L65) (async) | `(s) → StorageSettings` | The saved settings over the defaults. |
| [`put`](../../backend/src/atlas/services/storage.py#L78) (async) | `(s, changes) → StorageSettings` | Change some settings, each checked against its allowed range; the rest stay. |
| [`measure`](../../backend/src/atlas/services/storage.py#L125) (async) | `(s, cfg) → dict[str, Any]` | Where the room goes, against the limit, and whether Atlas is ok, near the limit, or full. |
| [`check_room`](../../backend/src/atlas/services/storage.py#L140) (async) | `() → None` | Before a new request: refuse it while storage is full (measured at most a minute ago). |
| [`tidy`](../../backend/src/atlas/services/storage.py#L154) (async) | `(*, now) → dict[str, Any]` | One clean-up pass, then a fresh measurement; pauses or resumes file indexing to match. |
| [`keep_tidy`](../../backend/src/atlas/services/storage.py#L241) (async) | `() → None` | Clean up at startup and every hour, for as long as the app runs. |
| [`view`](../../backend/src/atlas/services/storage.py#L250) | `(cfg, usage) → dict[str, Any]` | What the Storage settings show: the settings, their defaults and ranges, and the measurement. |

<details><summary>5 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_files`](../../backend/src/atlas/services/storage.py#L96) | `() → dict[str, int]` | Bytes in the data folder: the database, the library's index, logs, and everything else. |
| [`_state`](../../backend/src/atlas/services/storage.py#L120) | `(used, limit, free, min_free) → str` | – |
| [`_cut_logs`](../../backend/src/atlas/services/storage.py#L190) | `(keep) → int` | Cut each log longer than `keep` bytes back to its last `keep` bytes, from the start of a line. |
| [`_compact`](../../backend/src/atlas/services/storage.py#L211) (async) | `() → None` | Give freed space back to the disk: fold the write-ahead log in, and rewrite the file when much is free. |
| [`_library_follows`](../../backend/src/atlas/services/storage.py#L225) (async) | `(s, state) → None` | Full: pause file indexing (remembering it was storage that paused it). Room again: resume it, unless the person had paused it themselves. |

</details>

Constants: `DAY`, `MB`, `KEY`, `TIDY_S`, `FRESH_S`, `LIMITS`

Uses: [core.config](core.md#atlas-core-config), [core.errors](core.md#atlas-core-errors), [core.logging](core.md#atlas-core-logging), [infra.db.repositories](infra.md#atlas-infra-db-repositories), [infra.db.session](infra.md#atlas-infra-db-session)

Used by: [container](core.md#atlas-container), [services.assistant](services.md#atlas-services-assistant)

## atlas/services/search/

Finding the right tools for a request: a keyword index (BM25), a vector index with several views per tool, and the per-person router that filters by permission.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-services-search) | – |
| [bm25.py](#atlas-services-search-bm25) | Small dependency-free BM25 (Okapi) index. |
| [router.py](#atlas-services-search-router) | Per-user tool router: semantic discovery over one user's ToolSet, permission-filtered. |
| [tool_index.py](#atlas-services-search-toolindex) | Multi-view tool index with hybrid search. |

<a id="atlas-services-search"></a>

### services.search

[`backend/src/atlas/services/search/__init__.py`](../../backend/src/atlas/services/search/__init__.py) · 1 lines

<a id="atlas-services-search-bm25"></a>

### services.search.bm25

[`backend/src/atlas/services/search/bm25.py`](../../backend/src/atlas/services/search/bm25.py) · 62 lines

> Small dependency-free BM25 (Okapi) index.

#### class `BM25Index`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/search/bm25.py#L13) | `(k1, b) → None` | – |
| [`upsert`](../../backend/src/atlas/services/search/bm25.py#L19) | `(doc_id, text) → None` | Index a document's words, replacing it if it was there. |
| [`remove`](../../backend/src/atlas/services/search/bm25.py#L30) | `(doc_id) → None` | Take a document out of the index. |
| [`search`](../../backend/src/atlas/services/search/bm25.py#L40) | `(query, allowed, k) → list[tuple[str, float]]` | The documents that best match a query by keywords, best first, optionally only among `allowed`. |

Uses: [domain.text](domain.md#atlas-domain-text)

Used by: [services.search.router](services.md#atlas-services-search-router), [services.search.tool_index](services.md#atlas-services-search-toolindex)

<a id="atlas-services-search-router"></a>

### services.search.router

[`backend/src/atlas/services/search/router.py`](../../backend/src/atlas/services/search/router.py) · 73 lines

> Per-user tool router: semantic discovery over one user's ToolSet, permission-filtered.

#### class `ToolRouter`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/search/router.py#L21) | `(*, session, index, tools, embedder, policy, principal, version) → None` | – |
| [`offerable`](../../backend/src/atlas/services/search/router.py#L27) | `(card) → bool` | Whether this person's rules let this tool be offered to the planner. |
| [`search`](../../backend/src/atlas/services/search/router.py#L31) (async) | `(query, *, k, boost_apps) → list[ToolCard]` | The tools that best fit a query (keywords plus meaning), among those that may be offered. |
| [`search_including_blocked`](../../backend/src/atlas/services/search/router.py#L36) (async) | `(query, *, k) → list[ToolCard]` | Every tool this user has, even ones their policy hides. Only used to explain a refusal. |
| [`best`](../../backend/src/atlas/services/search/router.py#L40) (async) | `(query, **kw) → ToolCard \| None` | The single best tool for a query, or None. |
| [`resolve_capability`](../../backend/src/atlas/services/search/router.py#L45) (async) | `(capability, intent, boost_apps, within) → ToolCard \| None` | Bind a planner capability to a tool, or None when it's a gap. |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`card_terms`](../../backend/src/atlas/services/search/router.py#L13) | `(card) → set[str]` | The words a tool can be found by: its name, descriptions, capabilities and example requests. |

Uses: [domain.models](domain.md#atlas-domain-models), [domain.policy](domain.md#atlas-domain-policy), [infra.embeddings.providers](infra.md#atlas-infra-embeddings-providers), [services.search.bm25](services.md#atlas-services-search-bm25), [services.search.tool_index](services.md#atlas-services-search-toolindex)

Used by: [api.v1.tools](entry-points.md#atlas-api-v1-tools), [services.assistant](services.md#atlas-services-assistant), [services.run.state](executor.md#atlas-services-run-state)

<a id="atlas-services-search-toolindex"></a>

### services.search.tool_index

[`backend/src/atlas/services/search/tool_index.py`](../../backend/src/atlas/services/search/tool_index.py) · 158 lines

> Multi-view tool index with hybrid search.
>
> Each tool gets several searchable *views* (its description, each example query, each
> capability phrase, its parameters). Every view has a BM25 entry and an embedding in the
> user's embedding space. A query is matched against views; scores collapse to the tool by
> best view; BM25 and vector rankings are fused with reciprocal rank fusion.
>
> Vectors: cosine similarity with numpy, in this process, over the vectors stored in SQLite.

#### class `ToolIndex`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/search/tool_index.py#L52) | `() → None` | – |
| [`index_tool`](../../backend/src/atlas/services/search/tool_index.py#L57) (async) | `(s, tool_id, card, embedder) → int` | Store a tool's views and their embeddings, replacing the old ones. |
| [`ensure_space`](../../backend/src/atlas/services/search/tool_index.py#L65) (async) | `(s, tool_ids, embedder) → int` | Embed any visible views not yet embedded in this space (lazy backfill when a user brings a new embedding model, or after system tools change). |
| [`search`](../../backend/src/atlas/services/search/tool_index.py#L76) (async) | `(s, tools, query, embedder, *, version, k, boost_apps, allowed) → list[ToolCard]` | The tools that best match a query: keyword and vector rankings fused, views collapsed to tools, apps the chat uses boosted. |
| [`invalidate`](../../backend/src/atlas/services/search/tool_index.py#L146) | `() → None` | Drop the in-memory indexes; they're rebuilt on the next search. |

<details><summary>3 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_bm25_rank`](../../backend/src/atlas/services/search/tool_index.py#L97) (async) | `(s, user_id, tool_ids, query, version) → list[str]` | – |
| [`_vector_rank`](../../backend/src/atlas/services/search/tool_index.py#L115) (async) | `(s, tool_ids, query, embedder, version) → list[str]` | – |
| [`_space_matrix`](../../backend/src/atlas/services/search/tool_index.py#L131) (async) | `(s, space, version) → tuple[list[str], np.ndarray]` | – |

</details>

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`build_views`](../../backend/src/atlas/services/search/tool_index.py#L28) | `(card) → list[tuple[str, str]]` | The texts a tool is found by, each embedded on its own: its description, each example request and each capability. |
| [`rrf`](../../backend/src/atlas/services/search/tool_index.py#L42) | `(*rankings, k) → dict[str, float]` | Reciprocal rank fusion: merge several best-first rankings into one score per item. |
| [`card_from_row`](../../backend/src/atlas/services/search/tool_index.py#L152) | `(row) → ToolCard` | A tool card from its database row. |

Constants: `MAX_VIEWS_PER_TOOL`

Uses: [domain.models](domain.md#atlas-domain-models), [infra.db](infra.md#atlas-infra-db), [infra.db.repositories](infra.md#atlas-infra-db-repositories), [infra.embeddings.providers](infra.md#atlas-infra-embeddings-providers), [services.search.bm25](services.md#atlas-services-search-bm25)

Used by: [container](core.md#atlas-container), [integrations.benchmark](integrations-and-plugins.md#atlas-integrations-benchmark), [services.assistant](services.md#atlas-services-assistant), [services.catalog](services.md#atlas-services-catalog), [services.onboarding](services.md#atlas-services-onboarding), [services.search.router](services.md#atlas-services-search-router)
