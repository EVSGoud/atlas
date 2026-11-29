# Foundation and wiring: core, container

Settings, errors, logging, security, and how it's all wired. Generated from the code by `docs/code-map/build.py`: edit the code's docstrings, or `docs/code-map/guide.json`, not this page.

[All reference pages](README.md) · [Code map](../code-map/index.html)

## atlas/

The backend package. Start with container.py (how it's wired) and services/assistant.py (what a chat does).

| File | What it's for |
|---|---|
| [__init__.py](#atlas) | – |
| [container.py](#atlas-container) | Composition root: builds every service once from Settings. The API, the CLI, the worker and the tests all start here, so wiring lives in exactly one place. |

<a id="atlas"></a>

### atlas

[`backend/src/atlas/__init__.py`](../../backend/src/atlas/__init__.py) · 1 lines

<a id="atlas-container"></a>

### container

[`backend/src/atlas/container.py`](../../backend/src/atlas/container.py) · 139 lines

> Composition root: builds every service once from Settings. The API, the CLI, the
> worker and the tests all start here, so wiring lives in exactly one place.

#### class `Container`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/container.py#L41) | `(settings, *, plugins, http_factory, retry_delay, mailer) → None` | – |
| [`load_plugin`](../../backend/src/atlas/container.py#L92) | `(spec) → Any` | `package.module` or `package.module:function`; the function receives the container and registers native tools (`container.natives.tool(...)`), pinned tools, etc. |
| [`on_startup`](../../backend/src/atlas/container.py#L99) | `(fn) → None` | Plugins start background work here (after the database is ready), and stop it in on_shutdown. |
| [`on_shutdown`](../../backend/src/atlas/container.py#L103) | `(fn) → None` | Register something a plugin needs to stop when Atlas shuts down. |
| [`handle_job`](../../backend/src/atlas/container.py#L107) (async) | `(job) → None` | Every background job lands here, in the worker (cloud) or the API process (local). |
| [`startup`](../../backend/src/atlas/container.py#L119) (async) | `() → None` | Sync native tools into the catalog (system tools are embedded with the offline embedder now; other embedding spaces are filled lazily on first use). |
| [`shutdown`](../../backend/src/atlas/container.py#L130) (async) | `() → None` | Stop plugins, wait for background jobs, stop local MCP programs, and close the database. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_queue_email`](../../backend/src/atlas/container.py#L114) (async) | `(msg) → None` | – |

</details>

Uses: [core.changes](core.md#atlas-core-changes), [core.config](core.md#atlas-core-config), [core.security](core.md#atlas-core-security), [infra.adapters.mcp_local](infra.md#atlas-infra-adapters-mcplocal), [infra.adapters.native](infra.md#atlas-infra-adapters-native), [infra.db.repositories](infra.md#atlas-infra-db-repositories), [infra.db.session](infra.md#atlas-infra-db-session), [infra.email](infra.md#atlas-infra-email), [infra.embeddings.providers](infra.md#atlas-infra-embeddings-providers), [infra.queue.jobs](infra.md#atlas-infra-queue-jobs), [integrations.mcp_registry](integrations-and-plugins.md#atlas-integrations-mcpregistry), [services.assistant](services.md#atlas-services-assistant), [services.auth](services.md#atlas-services-auth), [services.catalog](services.md#atlas-services-catalog), [services.chats](services.md#atlas-services-chats), [services.connections](services.md#atlas-services-connections), [services.desktop](services.md#atlas-services-desktop), [services.executor](services.md#atlas-services-executor), [services.models](services.md#atlas-services-models), [services.oauth](services.md#atlas-services-oauth), [services.onboarding](services.md#atlas-services-onboarding), [services.planner](services.md#atlas-services-planner), [services.policies](services.md#atlas-services-policies), [services.preferences](services.md#atlas-services-preferences), [services.search.tool_index](services.md#atlas-services-search-toolindex), [services.servers](services.md#atlas-services-servers), [services.setup](services.md#atlas-services-setup)

Used by: [api.app](entry-points.md#atlas-api-app), [api.deps](entry-points.md#atlas-api-deps), [api.v1.auth](entry-points.md#atlas-api-v1-auth), [api.v1.chat](entry-points.md#atlas-api-v1-chat), [api.v1.connections](entry-points.md#atlas-api-v1-connections), [api.v1.conversations](entry-points.md#atlas-api-v1-conversations), [api.v1.library](entry-points.md#atlas-api-v1-library), [api.v1.models](entry-points.md#atlas-api-v1-models), [api.v1.policies](entry-points.md#atlas-api-v1-policies), [api.v1.preferences](entry-points.md#atlas-api-v1-preferences), [api.v1.setup](entry-points.md#atlas-api-v1-setup), [api.v1.tools](entry-points.md#atlas-api-v1-tools), [api.v1.vault](entry-points.md#atlas-api-v1-vault), [cli](entry-points.md#atlas-cli), [workers.arq_worker](entry-points.md#atlas-workers-arqworker)

## atlas/core/

The foundation every layer may use: settings from the environment, error types with stable codes, logging with secrets redacted, encryption and outbound URL checks.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-core) | – |
| [changes.py](#atlas-core-changes) | In-process "this changed" signals, keyed by name (a run id), for the live update streams. |
| [config.py](#atlas-core-config) | All configuration comes from environment variables (prefix ATLAS_) or a .env file. |
| [errors.py](#atlas-core-errors) | Application errors with stable codes; the API maps them to HTTP responses. |
| [logging.py](#atlas-core-logging) | Structured logging with a per-request id. Secrets are redacted before anything is written. |
| [redact.py](#atlas-core-redact) | Secrets taken out of text before it's logged, stored or shown: API keys, tokens, JWTs, card-like numbers. |
| [security.py](#atlas-core-security) | Security primitives: credential encryption, password hashing, outbound URL checks. |

<a id="atlas-core"></a>

### core

[`backend/src/atlas/core/__init__.py`](../../backend/src/atlas/core/__init__.py) · 1 lines

<a id="atlas-core-changes"></a>

### core.changes

[`backend/src/atlas/core/changes.py`](../../backend/src/atlas/core/changes.py) · 35 lines

> In-process "this changed" signals, keyed by name (a run id), for the live update streams.
>
> A waiter wakes as soon as something in this process notifies its key; its timeout also catches changes
> made elsewhere (cloud workers save runs in their own processes), at the cost of a short delay.

#### class `Changes`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/core/changes.py#L12) | `() → None` | – |
| [`notify`](../../backend/src/atlas/core/changes.py#L15) | `(key) → None` | Wake everyone waiting on this key (a run changed: its live stream sends the update). |
| [`wait`](../../backend/src/atlas/core/changes.py#L20) (async) | `(key, within) → bool` | True if notified within `within` seconds, else False. |

Used by: [container](core.md#atlas-container), [services.assistant](services.md#atlas-services-assistant)

<a id="atlas-core-config"></a>

### core.config

[`backend/src/atlas/core/config.py`](../../backend/src/atlas/core/config.py) · 251 lines

> All configuration comes from environment variables (prefix ATLAS_) or a .env file.
>
> ATLAS_MODE=local  -> SQLite in the user's data folder, in-process queue, localhost endpoints allowed.
> ATLAS_MODE=cloud  -> Postgres + pgvector, Redis/arq queue, strict outbound URL checks, secrets required.

#### class `Settings(BaseSettings)`

| Name | Arguments | What it does |
|---|---|---|
| [`secure_cookies`](../../backend/src/atlas/core/config.py#L163) | `() → bool` | Whether cookies are marked Secure (the public address is https). |
| [`is_postgres`](../../backend/src/atlas/core/config.py#L168) | `() → bool` | Whether the database is Postgres (cloud) rather than SQLite (local). |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_defaults`](../../backend/src/atlas/core/config.py#L119) | `() → Settings` | – |

</details>

#### class `_Keychain`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/core/config.py#L224) | `(account) → None` | – |
| [`get`](../../backend/src/atlas/core/config.py#L227) | `() → str \| None` | The key from the OS keychain, or None if there's no keychain or nothing stored. |
| [`put`](../../backend/src/atlas/core/config.py#L235) | `(value) → bool` | Store the key in the OS keychain; whether it's really there afterwards. |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`get_settings`](../../backend/src/atlas/core/config.py#L248) | `() → Settings` | The settings, read once from the environment and .env. |

<details><summary>4 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_bundled_web_dir`](../../backend/src/atlas/core/config.py#L173) | `() → Path \| None` | The web app shipped inside the package (`make dist` copies it there), else the repo's frontend/. |
| [`_token`](../../backend/src/atlas/core/config.py#L182) | `() → str` | – |
| [`_fernet`](../../backend/src/atlas/core/config.py#L187) | `() → str` | – |
| [`_local_secret`](../../backend/src/atlas/core/config.py#L192) | `(data_dir, name, make, keychain) → str` | Local mode: a secret kept in the OS keychain (Windows Credential Manager, macOS Keychain, Secret Service), so a copy of the data folder alone can't decrypt the saved API keys. A key file from before moves into the keychain. Without a usable keychain it stays a file only this user can read. |

</details>

Used by: [cli](entry-points.md#atlas-cli), [container](core.md#atlas-container), [infra.db.migrations.env](infra.md#atlas-infra-db-migrations-env), [infra.email](infra.md#atlas-infra-email), [services.assistant](services.md#atlas-services-assistant), [services.auth](services.md#atlas-services-auth), [services.connections](services.md#atlas-services-connections), [services.desktop](services.md#atlas-services-desktop), [services.models](services.md#atlas-services-models), [services.oauth](services.md#atlas-services-oauth), [services.preferences](services.md#atlas-services-preferences), [services.servers](services.md#atlas-services-servers), [workers.arq_worker](entry-points.md#atlas-workers-arqworker)

<a id="atlas-core-errors"></a>

### core.errors

[`backend/src/atlas/core/errors.py`](../../backend/src/atlas/core/errors.py) · 42 lines

> Application errors with stable codes; the API maps them to HTTP responses.

#### class `AppError(Exception)`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/core/errors.py#L9) | `(message, *, code) → None` | – |

#### class `BadRequest(AppError)`

#### class `Unauthorized(AppError)`

#### class `Forbidden(AppError)`

#### class `NotFound(AppError)`

#### class `Conflict(AppError)`

#### class `RateLimited(AppError)`

#### class `UpstreamError(AppError)`

Used by: [api.app](entry-points.md#atlas-api-app), [api.deps](entry-points.md#atlas-api-deps), [api.v1.auth](entry-points.md#atlas-api-v1-auth), [api.v1.connections](entry-points.md#atlas-api-v1-connections), [api.v1.library](entry-points.md#atlas-api-v1-library), [api.v1.models](entry-points.md#atlas-api-v1-models), [api.v1.tools](entry-points.md#atlas-api-v1-tools), [api.v1.vault](entry-points.md#atlas-api-v1-vault), [core.security](core.md#atlas-core-security), [infra.adapters.http](infra.md#atlas-infra-adapters-http), [infra.adapters.mcp](infra.md#atlas-infra-adapters-mcp), [infra.db.repositories.llm_profiles](infra.md#atlas-infra-db-repositories-llmprofiles), [infra.db.repositories.policies](infra.md#atlas-infra-db-repositories-policies), [infra.db.repositories.runs](infra.md#atlas-infra-db-repositories-runs), [infra.db.repositories.tools](infra.md#atlas-infra-db-repositories-tools), [infra.ratelimit](infra.md#atlas-infra-ratelimit), [integrations.mcp_registry](integrations-and-plugins.md#atlas-integrations-mcpregistry), [services.assistant](services.md#atlas-services-assistant), [services.auth](services.md#atlas-services-auth), [services.chats](services.md#atlas-services-chats), [services.desktop](services.md#atlas-services-desktop), [services.llm_onboarding](services.md#atlas-services-llmonboarding), [services.mcp_auth](services.md#atlas-services-mcpauth), [services.models](services.md#atlas-services-models), [services.oauth](services.md#atlas-services-oauth), [services.onboarding](services.md#atlas-services-onboarding), [services.policies](services.md#atlas-services-policies), [services.preferences](services.md#atlas-services-preferences), [services.servers](services.md#atlas-services-servers)

<a id="atlas-core-logging"></a>

### core.logging

[`backend/src/atlas/core/logging.py`](../../backend/src/atlas/core/logging.py) · 45 lines

> Structured logging with a per-request id. Secrets are redacted before anything is written.

#### class `_Formatter(logging.Formatter)`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/core/logging.py#L16) | `(as_json) → None` | – |
| [`format`](../../backend/src/atlas/core/logging.py#L20) | `(record) → str` | One log line, secrets redacted: plain text, or JSON with the request id and any extra data. |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`setup_logging`](../../backend/src/atlas/core/logging.py#L33) | `(level, as_json) → None` | Send logs to stdout at this level, as plain text or JSON. |
| [`get_logger`](../../backend/src/atlas/core/logging.py#L42) | `(name) → logging.Logger` | A named logger. |

Uses: [core.redact](core.md#atlas-core-redact)

Used by: [api.app](entry-points.md#atlas-api-app), [cli](entry-points.md#atlas-cli), [infra.email](infra.md#atlas-infra-email), [infra.queue.jobs](infra.md#atlas-infra-queue-jobs), [infra.ratelimit](infra.md#atlas-infra-ratelimit), [services.assistant](services.md#atlas-services-assistant), [services.auth](services.md#atlas-services-auth), [services.connections](services.md#atlas-services-connections), [services.conversation](services.md#atlas-services-conversation), [services.onboarding](services.md#atlas-services-onboarding), [workers.arq_worker](entry-points.md#atlas-workers-arqworker)

<a id="atlas-core-redact"></a>

### core.redact

[`backend/src/atlas/core/redact.py`](../../backend/src/atlas/core/redact.py) · 21 lines

> Secrets taken out of text before it's logged, stored or shown: API keys, tokens, JWTs, card-like numbers.
>
> It lives in core (not domain/guardrails) because logging needs it, and core sits below every other layer.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`redact`](../../backend/src/atlas/core/redact.py#L16) | `(text) → str` | The text with secrets replaced by placeholders: API keys, tokens, JWTs and card-like numbers. |

Constants: `SECRET_PATTERNS`

Used by: [core.logging](core.md#atlas-core-logging), [domain.guardrails.patterns](domain.md#atlas-domain-guardrails-patterns)

<a id="atlas-core-security"></a>

### core.security

[`backend/src/atlas/core/security.py`](../../backend/src/atlas/core/security.py) · 95 lines

> Security primitives: credential encryption, password hashing, outbound URL checks.

#### class `Cipher`

Encrypts what shouldn't sit readable in the database: provider API keys, connection tokens, and through SealedText everything people say and tools return.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/core/security.py#L21) | `(key) → None` | – |
| [`encrypt`](../../backend/src/atlas/core/security.py#L24) | `(plaintext) → str` | Encrypt text with the app's key (Fernet). |
| [`decrypt`](../../backend/src/atlas/core/security.py#L28) | `(token) → str` | Decrypt text encrypted with the app's key; ValueError if the key is wrong. |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`mask`](../../backend/src/atlas/core/security.py#L36) | `(secret) → str` | A secret shown safely: its first three and last four characters, or dots for a short one. |
| [`hash_password`](../../backend/src/atlas/core/security.py#L42) | `(password, salt) → str` | A password hash (scrypt, with a random salt), stored as scrypt$salt$digest. |
| [`verify_password`](../../backend/src/atlas/core/security.py#L49) | `(password, stored) → bool` | Whether a password matches its stored hash. |
| [`sha256`](../../backend/src/atlas/core/security.py#L59) | `(s) → str` | The SHA-256 of text, in hex (tokens are stored this way, never as they are). |
| [`check_outbound_url`](../../backend/src/atlas/core/security.py#L68) | `(url, *, allow_private) → str` | Validate a user-supplied URL (LLM endpoint, MCP server) before we call it. |

Constants: `_BLOCKED_HOSTS`

Uses: [core.errors](core.md#atlas-core-errors)

Used by: [api.v1.models](entry-points.md#atlas-api-v1-models), [container](core.md#atlas-container), [infra.adapters.http](infra.md#atlas-infra-adapters-http), [infra.adapters.mcp](infra.md#atlas-infra-adapters-mcp), [services.assistant](services.md#atlas-services-assistant), [services.auth](services.md#atlas-services-auth), [services.connections](services.md#atlas-services-connections), [services.desktop](services.md#atlas-services-desktop), [services.mcp_auth](services.md#atlas-services-mcpauth), [services.models](services.md#atlas-services-models), [services.oauth](services.md#atlas-services-oauth), [services.onboarding](services.md#atlas-services-onboarding), [services.servers](services.md#atlas-services-servers)
