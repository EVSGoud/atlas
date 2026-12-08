# Outside world: infra

Database, models, embeddings, queue and tool adapters. Generated from the code by `docs/code-map/build.py`: edit the code's docstrings, or `docs/code-map/guide.json`, not this page.

[All reference pages](README.md) · [Code map](../code-map/index.html)

## atlas/infra/

Adapters to the outside world. Each folder hides one kind of outside system behind a small interface.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-infra) | – |
| [email.py](#atlas-infra-email) | Account emails (verification, password reset) for the optional several-accounts setup. Nothing is ever sent off this computer: each message is written to Atlas's log, where the person running Atlas finds the link. |
| [ratelimit.py](#atlas-infra-ratelimit) | Token-bucket rate limits per (key, bucket), kept in memory. Buckets can have their own rate (sign-in is much stricter than chat). |
| [system.py](#atlas-infra-system) | Facts about the computer Atlas runs on (local mode): battery and power. |

<a id="atlas-infra"></a>

### infra

[`backend/src/atlas/infra/__init__.py`](../../backend/src/atlas/infra/__init__.py) · 1 lines

<a id="atlas-infra-email"></a>

### infra.email

[`backend/src/atlas/infra/email.py`](../../backend/src/atlas/infra/email.py) · 48 lines

> Account emails (verification, password reset) for the optional several-accounts setup. Nothing is ever
> sent off this computer: each message is written to Atlas's log, where the person running Atlas finds the link.

#### class `Email`

#### class `Mailer(Protocol)`

| Name | Arguments | What it does |
|---|---|---|
| [`send`](../../backend/src/atlas/infra/email.py#L22) (async) | `(msg) → None` | Send an email. |

#### class `LogMailer`

The link shows up in Atlas's log on this computer.

| Name | Arguments | What it does |
|---|---|---|
| [`send`](../../backend/src/atlas/infra/email.py#L29) (async) | `(msg) → None` | Write the email to the log instead of sending it. |

#### class `MemoryMailer`

Tests: keeps what was sent.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/email.py#L37) | `() → None` | – |
| [`send`](../../backend/src/atlas/infra/email.py#L40) (async) | `(msg) → None` | Keep the email in memory (tests read it from `sent`). |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`make_mailer`](../../backend/src/atlas/infra/email.py#L45) | `() → Mailer` | The mailer Atlas uses: one that writes emails to the log. |

Uses: [core.logging](core.md#atlas-core-logging)

Used by: [container](core.md#atlas-container), [services.auth](services.md#atlas-services-auth)

<a id="atlas-infra-ratelimit"></a>

### infra.ratelimit

[`backend/src/atlas/infra/ratelimit.py`](../../backend/src/atlas/infra/ratelimit.py) · 34 lines

> Token-bucket rate limits per (key, bucket), kept in memory. Buckets can have their own rate (sign-in is much
> stricter than chat).

#### class `RateLimiter`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/ratelimit.py#L15) | `(rate_per_min, burst, rates) → None` | – |
| [`check`](../../backend/src/atlas/infra/ratelimit.py#L24) (async) | `(key, bucket) → None` | Use one request from the key's bucket; RateLimited if it's empty. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_rate`](../../backend/src/atlas/infra/ratelimit.py#L20) | `(bucket) → tuple[float, int]` | – |

</details>

Uses: [core.errors](core.md#atlas-core-errors), [core.logging](core.md#atlas-core-logging)

Used by: [api.deps](entry-points.md#atlas-api-deps)

<a id="atlas-infra-system"></a>

### infra.system

[`backend/src/atlas/infra/system.py`](../../backend/src/atlas/infra/system.py) · 59 lines

> Facts about the computer Atlas runs on (local mode): battery and power.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`battery`](../../backend/src/atlas/infra/system.py#L11) | `() → dict[str, Any] \| None` | {"percent", "plugged_in", "minutes_left"}, or None on machines without a battery. |
| [`on_battery`](../../backend/src/atlas/infra/system.py#L23) | `() → bool` | Whether this computer is running on battery (False when there's no battery, or it's unknown). |

<details><summary>3 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_windows`](../../backend/src/atlas/infra/system.py#L29) | `() → dict[str, Any] \| None` | – |
| [`_mac`](../../backend/src/atlas/infra/system.py#L42) | `() → dict[str, Any] \| None` | – |
| [`_linux`](../../backend/src/atlas/infra/system.py#L50) | `() → dict[str, Any] \| None` | – |

</details>

Used by: [library.manager](library.md#atlas-library-manager), [library.worker](library.md#atlas-library-worker), [plugins.laptop](integrations-and-plugins.md#atlas-plugins-laptop)

## atlas/infra/adapters/

How a tool is actually called: MCP servers (remote, or programs on this computer), HTTP endpoints, and native Python tools. base.py is the interface and the per-person credential vault.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-infra-adapters) | – |
| [base.py](#atlas-infra-adapters-base) | Adapter interface + the per-user credential vault adapters read from. |
| [http.py](#atlas-infra-adapters-http) | Calls a REST endpoint described by the tool's Binding. |
| [mcp.py](#atlas-infra-adapters-mcp) | The only place in the system that speaks MCP. |
| [mcp_local.py](#atlas-infra-adapters-mcplocal) | MCP servers that are programs on this computer, spoken to over stdio (the MCP SDK's stdio client). |
| [native.py](#atlas-infra-adapters-native) | Native tools: Python coroutines shipped with the server (or a plugin). Their cards are synced into the database as system tools at startup; the functions stay in-process. |

<a id="atlas-infra-adapters"></a>

### infra.adapters

[`backend/src/atlas/infra/adapters/__init__.py`](../../backend/src/atlas/infra/adapters/__init__.py) · 1 lines

<a id="atlas-infra-adapters-base"></a>

### infra.adapters.base

[`backend/src/atlas/infra/adapters/base.py`](../../backend/src/atlas/infra/adapters/base.py) · 110 lines

> Adapter interface + the per-user credential vault adapters read from.

#### class `NotConnected(Exception)`

The user hasn't connected the app this tool needs (or its credential stopped working). Carries a link the user can open to sign in or paste a key.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/adapters/base.py#L16) | `(auth_ref, connect_url, reason, how)` | – |

#### class `Vault(Protocol)`

One user's credentials. Tokens never reach the model.

| Name | Arguments | What it does |
|---|---|---|
| [`is_connected`](../../backend/src/atlas/infra/adapters/base.py#L24) | `(user_id, auth_ref) → bool` | Whether this person has a credential for the app. |
| [`auth_headers`](../../backend/src/atlas/infra/adapters/base.py#L26) | `(user_id, auth_ref) → dict[str, str]` | The HTTP headers that sign a request in as this person for the app. |
| [`secret`](../../backend/src/atlas/infra/adapters/base.py#L28) | `(user_id, auth_ref) → str` | This person's credential for the app. |
| [`connect_url`](../../backend/src/atlas/infra/adapters/base.py#L30) | `(user_id, auth_ref) → str` | A link for this person to connect the app (sign in, or paste a key). |
| [`how_to_connect`](../../backend/src/atlas/infra/adapters/base.py#L32) | `(auth_ref) → str` | How the app is connected: "oauth" (sign in), "api_key" or "token". |
| [`reject`](../../backend/src/atlas/infra/adapters/base.py#L34) | `(auth_ref, reason) → None` | The app refused the credential: stop using it for this run (afterwards it is renewed, or the person asked again). |
| [`want_more`](../../backend/src/atlas/infra/adapters/base.py#L36) | `(auth_ref, scopes) → None` | Note that the app asked for more access than the sign-in gave, so the next sign-in asks for it. |

#### class `UserVault`

Snapshot of one user's working credentials, loaded per run (see services/connections.py).

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/adapters/base.py#L47) | `(user_id, secrets, connect_base, how, link) → None` | – |
| [`is_connected`](../../backend/src/atlas/infra/adapters/base.py#L62) | `(user_id, auth_ref) → bool` | Whether this person has a credential for the app (only ever for the vault's own person). |
| [`auth_headers`](../../backend/src/atlas/infra/adapters/base.py#L67) | `(user_id, auth_ref) → dict[str, str]` | A bearer Authorization header with this person's credential for the app. |
| [`secret`](../../backend/src/atlas/infra/adapters/base.py#L71) | `(user_id, auth_ref) → str` | The raw token or API key, for adapters that place it themselves (custom header, query). |
| [`connect_url`](../../backend/src/atlas/infra/adapters/base.py#L80) | `(user_id, auth_ref) → str` | A signed link for this person to connect the app. |
| [`how_to_connect`](../../backend/src/atlas/infra/adapters/base.py#L85) | `(auth_ref) → str` | How the app is connected: "oauth", "api_key" or "token" (the default). |
| [`reject`](../../backend/src/atlas/infra/adapters/base.py#L89) | `(auth_ref, reason) → None` | The API refused this credential (401): stop using it for the rest of the run. |
| [`want_more`](../../backend/src/atlas/infra/adapters/base.py#L94) | `(auth_ref, scopes) → None` | The service said the sign-in works but needs more access (insufficient_scope): the next sign-in asks for it. Renewing the token wouldn't help, since a renewed token has the same access. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_check`](../../backend/src/atlas/infra/adapters/base.py#L58) | `(user_id) → None` | – |

</details>

#### class `CallContext`

#### class `Adapter(Protocol)`

| Name | Arguments | What it does |
|---|---|---|
| [`call`](../../backend/src/atlas/infra/adapters/base.py#L108) (async) | `(card, args, ctx) → ToolResult` | Call one tool with these arguments, as the person in `ctx`; the result, or what went wrong, as a ToolResult. |

Uses: [domain.models](domain.md#atlas-domain-models)

Used by: [infra.adapters.http](infra.md#atlas-infra-adapters-http), [infra.adapters.mcp](infra.md#atlas-infra-adapters-mcp), [infra.adapters.native](infra.md#atlas-infra-adapters-native), [services.assistant](services.md#atlas-services-assistant), [services.connections](services.md#atlas-services-connections), [services.run.calls](executor.md#atlas-services-run-calls), [services.run.state](executor.md#atlas-services-run-state)

<a id="atlas-infra-adapters-http"></a>

### infra.adapters.http

[`backend/src/atlas/infra/adapters/http.py`](../../backend/src/atlas/infra/adapters/http.py) · 135 lines

> Calls a REST endpoint described by the tool's Binding.
>
> Egress control: the URL comes only from the binding (set at registration time),
> never from the model's arguments; path arguments are URL-encoded into it.
>
> Placement modes: all arguments in the body, the query string or the path template, or
> "sections" (imported catalogs such as ACI), where each argument has its own section
> (path / query / header / body) and hidden parameters carry fixed values.

#### class `HttpAdapter`

Every request, and every redirect it's sent on, is checked against the outbound rules at the moment it's made: an address that was public when the tool was registered can point somewhere private later, or redirect there. A credential is never carried to another host, and an answer bigger than MAX_RESPONSE_BYTES is refused.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/adapters/http.py#L70) | `(client, *, allow_private) → None` | – |
| [`call`](../../backend/src/atlas/infra/adapters/http.py#L74) (async) | `(card, args, ctx) → ToolResult` | Call a REST endpoint as the tool's binding describes it: each argument in its place (path, query, header, body), the person's credential, the address checked at every request and redirect, and the answer capped in size. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_send`](../../backend/src/atlas/infra/adapters/http.py#L102) (async) | `(method, url, seconds, secret, kw) → tuple[int, bytes]` | – |

</details>

#### class `Refused(Exception)`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/adapters/http.py#L132) | `(message, status) → None` | – |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`build_request`](../../backend/src/atlas/infra/adapters/http.py#L25) | `(b, args, secret) → dict[str, Any]` | Method, URL and httpx keyword arguments for one call. Pure, so it can be tested directly. |

Constants: `MAX_REDIRECTS`, `MAX_RESPONSE_BYTES`

Uses: [core.errors](core.md#atlas-core-errors), [core.security](core.md#atlas-core-security), [domain.models](domain.md#atlas-domain-models), [infra.adapters.base](infra.md#atlas-infra-adapters-base)

Used by: [infra.adapters.mcp](infra.md#atlas-infra-adapters-mcp), [services.assistant](services.md#atlas-services-assistant)

<a id="atlas-infra-adapters-mcp"></a>

### infra.adapters.mcp

[`backend/src/atlas/infra/adapters/mcp.py`](../../backend/src/atlas/infra/adapters/mcp.py) · 301 lines

> The only place in the system that speaks MCP.
>
> Listing (ingestion) and calling go through the official MCP client SDK over
> Streamable HTTP. Sessions are per (user, server) because each user's auth differs.
> Works with the MCP Python SDK 2.x (`streamable_http_client`) and 1.x (`streamablehttp_client`).
>
> What a tool's failure means is worked out here, so the rest of Atlas reads MCP failures like any other: a server
> that wants sign-in is 401, a tool that says it couldn't find something is 404, one that rejects its arguments is 400,
> and a server that can't be reached is 503 (the only one that counts as temporary).

#### class `McpServer`

#### class `ServerRefused(Exception)`

The server answered with an HTTP error. The SDK reports these as a bare JSON-RPC error (-32603) and drops the status, so it's noted on the way in (a response hook) and raised with the status kept.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/adapters/mcp.py#L59) | `(status, challenge) → None` | – |

#### class `McpAdapter`

Built per request with only the caller's servers, so a user's tools can never be routed to another user's server.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/adapters/mcp.py#L215) | `(servers, *, allow_private, local) → None` | – |
| [`register_server`](../../backend/src/atlas/infra/adapters/mcp.py#L221) | `(server) → None` | Let this adapter call the server's tools. |
| [`list_tools`](../../backend/src/atlas/infra/adapters/mcp.py#L233) (async) | `(server_id, headers) → list[dict[str, Any]]` | Every tool the server has: a long list comes in pages, and each page is fetched. |
| [`call`](../../backend/src/atlas/infra/adapters/mcp.py#L252) (async) | `(card, args, ctx) → ToolResult` | Call a tool on its MCP server, as the person: signed in where the server needs it, the address checked, the answer capped in size, and the server's questions passed to the person. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_open`](../../backend/src/atlas/infra/adapters/mcp.py#L225) | `(srv, headers, ask, server) → contextlib.AbstractAsyncContextManager[Any]` | – |

</details>

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`asking`](../../backend/src/atlas/infra/adapters/mcp.py#L68) | `(ask, server) → Any` | The SDK's elicitation callback for one call: the server's question goes to `ask` (the run's, see Executor._asker), read and checked first (domain/elicitation.py). No `ask` (a backup, an undo, a listing): declined. |
| [`mcp_session`](../../backend/src/atlas/infra/adapters/mcp.py#L84) (async) | `(url, headers, on_question) → AsyncIterator[Any]` | An open session with a remote MCP server (Streamable HTTP), with these headers. A refused request is raised with its HTTP status kept; `on_question` takes the server's questions to the person. |
| [`status_of`](../../backend/src/atlas/infra/adapters/mcp.py#L137) | `(error) → int \| None` | The HTTP status somewhere inside a transport failure: the SDK wraps it in task-group errors. |
| [`challenge_of`](../../backend/src/atlas/infra/adapters/mcp.py#L150) | `(error) → str` | The WWW-Authenticate header the server refused with, if any (see ServerRefused). |
| [`wanted_scope`](../../backend/src/atlas/infra/adapters/mcp.py#L162) | `(challenge) → str \| None` | `Bearer error="insufficient_scope", scope="files:write"`: signed in, but this needs more access. None when the refusal is something else. |
| [`explain`](../../backend/src/atlas/infra/adapters/mcp.py#L171) | `(error) → str` | A transport failure in words a person (and the rethink) can act on, instead of 'unhandled errors in a TaskGroup'. |
| [`read_status`](../../backend/src/atlas/infra/adapters/mcp.py#L191) | `(message) → int \| None` | The HTTP status an error message implies ("401 Unauthorized" → 401), or None. |

<details><summary>3 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_hints`](../../backend/src/atlas/infra/adapters/mcp.py#L123) | `(tool) → dict[str, Any]` | – |
| [`_field`](../../backend/src/atlas/infra/adapters/mcp.py#L128) | `(obj, *names) → Any` | SDK 2.x names fields in snake_case, 1.x in camelCase. |
| [`_as_data`](../../backend/src/atlas/infra/adapters/mcp.py#L199) | `(text) → Any` | A result sent as JSON text (a common habit of servers without an output schema) becomes the data itself, so a later step can use its fields. Anything else stays text. |

</details>

Constants: `MAX_LIST_PAGES`, `SIGN_IN`, `_SAYS`, `ASK_READ_TIMEOUT_S`

Uses: [core.errors](core.md#atlas-core-errors), [core.security](core.md#atlas-core-security), [domain.elicitation](domain.md#atlas-domain-elicitation), [domain.models](domain.md#atlas-domain-models), [infra.adapters.base](infra.md#atlas-infra-adapters-base), [infra.adapters.http](infra.md#atlas-infra-adapters-http), [infra.adapters.mcp_local](infra.md#atlas-infra-adapters-mcplocal)

Used by: [services.assistant](services.md#atlas-services-assistant), [services.onboarding](services.md#atlas-services-onboarding)

<a id="atlas-infra-adapters-mcplocal"></a>

### infra.adapters.mcp_local

[`backend/src/atlas/infra/adapters/mcp_local.py`](../../backend/src/atlas/infra/adapters/mcp_local.py) · 207 lines

> MCP servers that are programs on this computer, spoken to over stdio (the MCP SDK's stdio client).
>
> Each is started the first time it's needed and kept running, so a server that holds state (an open browser, a
> database connection) keeps it between calls, and later calls skip the start-up. It stops after IDLE_S without use,
> when Atlas shuts down, or when the server is changed or removed. If it crashes, the call that saw it says why (from
> the last lines it wrote to its log), and the next call starts it again.
>
> One task owns each running program: it opens the connection and is the only one that closes it, because the SDK's
> connection must be closed by the task that opened it. Calls borrow the open session from any task.
>
> The program gets only a minimal environment (the SDK's default: PATH and the like, nothing of Atlas's own), plus
> the variables the person gave for it. Its error output goes to a log file per server.

#### class `LocalServerFailed(Exception)`

Said in words: the program couldn't start, or stopped.

#### class `_Running`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/adapters/mcp_local.py#L58) | `(key) → None` | – |

#### class `LocalServers`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/adapters/mcp_local.py#L69) | `(log_dir) → None` | – |
| [`log_path`](../../backend/src/atlas/infra/adapters/mcp_local.py#L74) | `(server_id) → Path` | Where a program's output is logged. |
| [`session`](../../backend/src/atlas/infra/adapters/mcp_local.py#L79) (async) | `(server_id, command, env, ask) → AsyncIterator[Any]` | An open session to the program, started if it isn't running. `ask` takes the program's questions to the person (MCP elicitation) while this call is the only one in flight (see _question). |
| [`tail`](../../backend/src/atlas/infra/adapters/mcp_local.py#L175) | `(server_id) → str` | The end of a program's log, to explain why it stopped. |
| [`stop`](../../backend/src/atlas/infra/adapters/mcp_local.py#L192) (async) | `(server_id) → None` | Stop a program if it's running. |
| [`running`](../../backend/src/atlas/infra/adapters/mcp_local.py#L199) | `() → list[str]` | The servers whose programs are running now. |
| [`close`](../../backend/src/atlas/infra/adapters/mcp_local.py#L203) (async) | `() → None` | Stop every program Atlas started (when Atlas stops). |

<details><summary>5 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_question`](../../backend/src/atlas/infra/adapters/mcp_local.py#L102) | `(server_id) → Any` | The one elicitation callback of a program's long-lived session. A question doesn't say which call it's for, so it goes to the call that asked only while that call is the only one in flight; with several, Atlas can't tell whose question it is and declines it rather than guess. |
| [`_ensure`](../../backend/src/atlas/infra/adapters/mcp_local.py#L114) (async) | `(server_id, command, env) → _Running` | – |
| [`_own`](../../backend/src/atlas/infra/adapters/mcp_local.py#L134) (async) | `(server_id, r, command, env) → None` | – |
| [`_why`](../../backend/src/atlas/infra/adapters/mcp_local.py#L162) | `(server_id, r) → str` | – |
| [`_stop`](../../backend/src/atlas/infra/adapters/mcp_local.py#L184) (async) | `(r) → None` | – |

</details>

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`check_command`](../../backend/src/atlas/infra/adapters/mcp_local.py#L36) | `(command, env) → None` | Refuse a command or environment Atlas won't run: empty, or with shell characters (& \| < > ^ " and line breaks). |

<details><summary>1 internal function</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_answered`](../../backend/src/atlas/infra/adapters/mcp_local.py#L48) | `(e) → bool` | The program itself answered with an error (it's still running), as opposed to the connection breaking. |

</details>

Constants: `IDLE_S`, `START_TIMEOUT_S`, `STOP_TIMEOUT_S`, `LOG_TAIL`, `UNSAFE`, `CONNECTION_CLOSED`

Used by: [container](core.md#atlas-container), [infra.adapters.mcp](infra.md#atlas-infra-adapters-mcp), [services.assistant](services.md#atlas-services-assistant), [services.onboarding](services.md#atlas-services-onboarding), [services.servers](services.md#atlas-services-servers)

<a id="atlas-infra-adapters-native"></a>

### infra.adapters.native

[`backend/src/atlas/infra/adapters/native.py`](../../backend/src/atlas/infra/adapters/native.py) · 195 lines

> Native tools: Python coroutines shipped with the server (or a plugin). Their cards are
> synced into the database as system tools at startup; the functions stay in-process.

#### class `Param`

What the model should know about one argument, beyond its Python type: `query: Annotated[str, Param("Part of the file name, or a glob like *.pdf", examples=["*.pdf"])]`. A plain string works too: `Annotated[str, "Part of the file name"]`.

#### class `ToolError(Exception)`

Raise from a native tool to signal a typed failure (status like HTTP).

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/adapters/native.py#L66) | `(message, status)` | – |

#### class `NativeRegistry`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/adapters/native.py#L72) | `() → None` | – |
| [`tool`](../../backend/src/atlas/infra/adapters/native.py#L76) | `(app, name, description, *, risk, capabilities, example_queries, input_schema, input_examples, saga, postconditions, expected_output, auth_ref, idempotent, tags, egress, confirm, ranked) → Callable[[NativeFn], NativeFn]` | Register a Python function as a tool: a decorator that records it and builds its card (risk, capabilities, input schema from the signature, undo, checks). |

#### class `NativeAdapter`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/adapters/native.py#L167) | `(registry) → None` | – |
| [`call`](../../backend/src/atlas/infra/adapters/native.py#L170) (async) | `(card, args, ctx) → ToolResult` | Call a native tool's Python function with the arguments, as the person in `ctx`. |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`arg`](../../backend/src/atlas/infra/adapters/native.py#L33) | `(description, **kw) → Param` | Describe a native tool's argument (its description, allowed values, default…) next to its type. |
| [`returns`](../../backend/src/atlas/infra/adapters/native.py#L41) | `(**fields) → dict[str, Any]` | A tool's output schema, from `name=(json_type, description)` or `(json_type, description, extra)`. Every field listed is required: the executor checks they're there, and the planner refers to them. |
| [`items`](../../backend/src/atlas/infra/adapters/native.py#L51) | `(**fields) → dict[str, Any]` | `items=` for a list of objects in returns(): field name -> json type. |
| [`namespaced`](../../backend/src/atlas/infra/adapters/native.py#L56) | `(app, tool) → str` | A tool's full name: app and tool, lower-cased and joined with "__" (gmail__send_email). |

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_schema_from_signature`](../../backend/src/atlas/infra/adapters/native.py#L103) | `(fn) → dict[str, Any]` | JSON Schema for a native tool's arguments, from its signature. Arguments starting with `_` are internal (filled by Atlas, e.g. by an undo step) and never shown to the model. |
| [`_prop`](../../backend/src/atlas/infra/adapters/native.py#L129) | `(ann) → dict[str, Any]` | One argument's schema: type, enum (Literal), description and limits (Annotated). |

</details>

Constants: `JSON_TYPES`

Uses: [domain.models](domain.md#atlas-domain-models), [infra.adapters.base](infra.md#atlas-infra-adapters-base)

Used by: [container](core.md#atlas-container), [plugins.laptop](integrations-and-plugins.md#atlas-plugins-laptop), [plugins.library](integrations-and-plugins.md#atlas-plugins-library), [services.assistant](services.md#atlas-services-assistant), [services.catalog](services.md#atlas-services-catalog), [services.onboarding](services.md#atlas-services-onboarding)

## atlas/infra/db/

The database: tables (models.py), sessions, column types (encrypted text and JSON, vectors) for SQLite, and Alembic migrations.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-infra-db) | – |
| [models.py](#atlas-infra-db-models) | ORM tables. Every user-owned row carries user_id; repositories always filter on it. |
| [session.py](#atlas-infra-db-session) | Async engine and session factory for Atlas's SQLite database. |
| [types.py](#atlas-infra-db-types) | Column types that work on both SQLite (local) and Postgres (cloud). |

<a id="atlas-infra-db"></a>

### infra.db

[`backend/src/atlas/infra/db/__init__.py`](../../backend/src/atlas/infra/db/__init__.py) · 1 lines

Used by: [infra.db.repositories.accounts](infra.md#atlas-infra-db-repositories-accounts), [infra.db.repositories.connections](infra.md#atlas-infra-db-repositories-connections), [infra.db.repositories.housekeeping](infra.md#atlas-infra-db-repositories-housekeeping), [infra.db.repositories.llm_profiles](infra.md#atlas-infra-db-repositories-llmprofiles), [infra.db.repositories.meta](infra.md#atlas-infra-db-repositories-meta), [infra.db.repositories.policies](infra.md#atlas-infra-db-repositories-policies), [infra.db.repositories.runs](infra.md#atlas-infra-db-repositories-runs), [infra.db.repositories.tools](infra.md#atlas-infra-db-repositories-tools), [services.auth](services.md#atlas-services-auth), [services.conversation](services.md#atlas-services-conversation), [services.desktop](services.md#atlas-services-desktop), [services.onboarding](services.md#atlas-services-onboarding), [services.search.tool_index](services.md#atlas-services-search-toolindex)

<a id="atlas-infra-db-models"></a>

### infra.db.models

[`backend/src/atlas/infra/db/models.py`](../../backend/src/atlas/infra/db/models.py) · 309 lines

> ORM tables. Every user-owned row carries user_id; repositories always filter on it.

#### class `Base(DeclarativeBase)`

#### class `User(Base)`

#### class `AuthSession(Base)`

One signed-in browser or app. Access tokens carry its id, so ending the session ends every token issued for it at once.

#### class `RefreshToken(Base)`

Stored only as a hash. Each one works once; using an old one again ends its session.

#### class `EmailToken(Base)`

Single-use links sent by email: confirm the address, or reset the password.

#### class `Device(Base)`

#### class `LlmProfile(Base)`

#### class `Connection(Base)`

#### class `OAuthState(Base)`

One sign-in attempt: ties the provider's callback to a user, an app and a PKCE verifier.

#### class `OAuthProvider(Base)`

How to sign in to one app: endpoints (from an imported catalog such as ACI) plus the OAuth client the operator registered with that provider (secret stored encrypted).

#### class `McpServerRow(Base)`

#### class `ToolRow(Base)`

#### class `ToolView(Base)`

One searchable text per tool view: description, each example query, each capability.

#### class `ToolViewEmbedding(Base)`

Embeddings are stored per embedding space ("provider:model") because users bring their own embedding models; system tools are embedded lazily in each space used.

#### class `UserToolSetting(Base)`

#### class `PolicyRow(Base)`

#### class `GrantRow(Base)`

#### class `AuditRow(Base)`

#### class `RunResult(Base)`

A large tool result, stored once instead of inside every save of its run (see AssistantService._stored).

#### class `AuditEvent(Base)`

Append-only: what was asked, planned, called, returned, approved and blocked. Rows have no foreign keys, so they outlive the chat they came from. `detail` is encrypted; the columns beside it are what you filter on.

#### class `SessionRow(Base)`

#### class `RunRow(Base)`

#### class `Memory(Base)`

#### class `AppMeta(Base)`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`new_id`](../../backend/src/atlas/infra/db/models.py#L14) | `() → str` | A new random id for a row. |
| [`now`](../../backend/src/atlas/infra/db/models.py#L19) | `() → float` | The time now, in seconds since the epoch. |

Uses: [infra.db.types](infra.md#atlas-infra-db-types)

Used by: [infra.db.migrations.env](infra.md#atlas-infra-db-migrations-env), [infra.db.session](infra.md#atlas-infra-db-session), [services.models](services.md#atlas-services-models)

<a id="atlas-infra-db-session"></a>

### infra.db.session

[`backend/src/atlas/infra/db/session.py`](../../backend/src/atlas/infra/db/session.py) · 52 lines

> Async engine and session factory for Atlas's SQLite database.

#### class `Database`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/db/session.py#L13) | `(url, cipher, *, echo) → None` | – |
| [`session`](../../backend/src/atlas/infra/db/session.py#L27) (async) | `() → AsyncIterator[AsyncSession]` | A database session: committed when the block ends, rolled back if it raises. |
| [`ping`](../../backend/src/atlas/infra/db/session.py#L37) (async) | `() → None` | Check the database answers (for /readyz). |
| [`create_all`](../../backend/src/atlas/infra/db/session.py#L43) (async) | `() → None` | Tests and throwaway setups only; the app itself uses Alembic migrations. |
| [`dispose`](../../backend/src/atlas/infra/db/session.py#L49) (async) | `() → None` | Close every database connection. |

Uses: [infra.db.models](infra.md#atlas-infra-db-models)

Used by: [container](core.md#atlas-container), [services.assistant](services.md#atlas-services-assistant), [services.onboarding](services.md#atlas-services-onboarding), [services.servers](services.md#atlas-services-servers), [services.storage](services.md#atlas-services-storage)

<a id="atlas-infra-db-types"></a>

### infra.db.types

[`backend/src/atlas/infra/db/types.py`](../../backend/src/atlas/infra/db/types.py) · 89 lines

> Column types that work on both SQLite (local) and Postgres (cloud).

#### class `SealedText(TypeDecorator[str])`

Text encrypted in the database and plain in Python. Database.__init__ puts the cipher on the dialect, so each engine uses its own key. A value without the prefix is from before encryption: it reads as it is, and seal_existing() encrypts it at startup. A value that can't be decrypted reads as a placeholder: losing the key shouldn't stop the app from starting.

| Name | Arguments | What it does |
|---|---|---|
| [`process_bind_param`](../../backend/src/atlas/infra/db/types.py#L34) | `(value, dialect) → Any` | Encrypt a value on its way into the database. |
| [`process_result_value`](../../backend/src/atlas/infra/db/types.py#L38) | `(value, dialect) → Any` | Decrypt a value on its way out (rows written before encryption are read as they are). |

<details><summary>4 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_dumps`](../../backend/src/atlas/infra/db/types.py#L25) | `(value) → str` | – |
| [`_loads`](../../backend/src/atlas/infra/db/types.py#L28) | `(text) → Any` | – |
| [`_unreadable`](../../backend/src/atlas/infra/db/types.py#L31) | `() → Any` | – |
| [`_legacy`](../../backend/src/atlas/infra/db/types.py#L49) | `(value) → Any` | – |

</details>

#### class `SealedJSON(SealedText)`

<details><summary>4 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_dumps`](../../backend/src/atlas/infra/db/types.py#L56) | `(value) → str` | – |
| [`_loads`](../../backend/src/atlas/infra/db/types.py#L59) | `(text) → Any` | – |
| [`_unreadable`](../../backend/src/atlas/infra/db/types.py#L62) | `() → Any` | – |
| [`_legacy`](../../backend/src/atlas/infra/db/types.py#L65) | `(value) → Any` | – |

</details>

#### class `VectorType(TypeDecorator[list[float]])`

An embedding as float32 bytes (no fixed dimension, so users can bring any embedding model); similarity is computed in-process.

| Name | Arguments | What it does |
|---|---|---|
| [`process_bind_param`](../../backend/src/atlas/infra/db/types.py#L76) | `(value, dialect) → Any` | A vector on its way into the database, as packed float32 bytes. |
| [`process_result_value`](../../backend/src/atlas/infra/db/types.py#L82) | `(value, dialect) → Any` | A vector on its way out, as a list of floats. |

Constants: `SEALED`, `UNREADABLE`

Used by: [infra.db.models](infra.md#atlas-infra-db-models)

## atlas/infra/db/migrations/

Alembic migrations: the database schema, one numbered step at a time.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-infra-db-migrations) | – |
| [env.py](#atlas-infra-db-migrations-env) | Alembic environment: async engine, URL from Atlas settings (or -x url=...). |

<a id="atlas-infra-db-migrations"></a>

### infra.db.migrations

[`backend/src/atlas/infra/db/migrations/__init__.py`](../../backend/src/atlas/infra/db/migrations/__init__.py) · 1 lines

<a id="atlas-infra-db-migrations-env"></a>

### infra.db.migrations.env

[`backend/src/atlas/infra/db/migrations/env.py`](../../backend/src/atlas/infra/db/migrations/env.py) · 83 lines

> Alembic environment: async engine, URL from Atlas settings (or -x url=...).

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`run_migrations_offline`](../../backend/src/atlas/infra/db/migrations/env.py#L33) | `() → None` | Write the migrations as SQL instead of running them (alembic --sql). |
| [`run_migrations_online`](../../backend/src/atlas/infra/db/migrations/env.py#L48) (async) | `() → None` | Run the migrations against the database. |

<details><summary>4 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_url`](../../backend/src/atlas/infra/db/migrations/env.py#L16) | `() → str` | – |
| [`_render_item`](../../backend/src/atlas/infra/db/migrations/env.py#L26) | `(type_, obj, autogen_context)` | – |
| [`_do_run`](../../backend/src/atlas/infra/db/migrations/env.py#L41) | `(connection) → None` | – |
| [`_run_online`](../../backend/src/atlas/infra/db/migrations/env.py#L56) | `() → None` | Works from a plain CLI and from inside a running event loop (app startup, tests). |

</details>

Uses: [core.config](core.md#atlas-core-config), [infra.db.models](infra.md#atlas-infra-db-models)

## atlas/infra/db/repositories/

Data access, one file per area. A repository for someone's data is created with their user id and every query filters on it, so one person never sees another's rows.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-infra-db-repositories) | Data access. User-owned data is only reachable through repositories constructed with a user_id, and every query they run filters on it. |
| [_base.py](#atlas-infra-db-repositories-base) | Shared by the repositories: the base for user-owned data, and the run states that count as unfinished. |
| [accounts.py](#atlas-infra-db-repositories-accounts) | Accounts and sign-in: users, password-reset and email tokens, sessions, desktop devices. |
| [connections.py](#atlas-infra-db-repositories-connections) | Connections to apps: a person's credentials, OAuth sign-ins in progress, and the OAuth apps (providers) Atlas signs in through. |
| [housekeeping.py](#atlas-infra-db-repositories-housekeeping) | App-wide clean-up queries for the storage service: how much each kind of data takes, and removing what's past its keep-for date. Like RunSweep, these work across every account on this computer; the storage service decides what to remove, and nothing here touches a run that hasn't finished. |
| [llm_profiles.py](#atlas-infra-db-repositories-llmprofiles) | The models a person has set up (provider, model, encrypted key). |
| [meta.py](#atlas-infra-db-repositories-meta) | App-wide values (the catalog version), and the startup job that encrypts rows written before encryption. |
| [policies.py](#atlas-infra-db-repositories-policies) | A person's rules for what tools may do without asking. |
| [runs.py](#atlas-infra-db-repositories-runs) | Chats and runs: sessions, runs and their saved snapshots, step results, the audit trail, the sweep that finds abandoned runs, and memory. |
| [tools.py](#atlas-infra-db-repositories-tools) | Tools and where they come from: MCP servers and the tool catalog. |

<a id="atlas-infra-db-repositories"></a>

### infra.db.repositories

[`backend/src/atlas/infra/db/repositories/__init__.py`](../../backend/src/atlas/infra/db/repositories/__init__.py) · 18 lines

> Data access. User-owned data is only reachable through repositories constructed with a
> user_id, and every query they run filters on it.
>
> One module per area; everything is importable from here.

Uses: [infra.db.repositories._base](infra.md#atlas-infra-db-repositories-base), [infra.db.repositories.accounts](infra.md#atlas-infra-db-repositories-accounts), [infra.db.repositories.connections](infra.md#atlas-infra-db-repositories-connections), [infra.db.repositories.housekeeping](infra.md#atlas-infra-db-repositories-housekeeping), [infra.db.repositories.llm_profiles](infra.md#atlas-infra-db-repositories-llmprofiles), [infra.db.repositories.meta](infra.md#atlas-infra-db-repositories-meta), [infra.db.repositories.policies](infra.md#atlas-infra-db-repositories-policies), [infra.db.repositories.runs](infra.md#atlas-infra-db-repositories-runs), [infra.db.repositories.tools](infra.md#atlas-infra-db-repositories-tools)

Used by: [cli](entry-points.md#atlas-cli), [container](core.md#atlas-container), [services.assistant](services.md#atlas-services-assistant), [services.auth](services.md#atlas-services-auth), [services.catalog](services.md#atlas-services-catalog), [services.chats](services.md#atlas-services-chats), [services.connections](services.md#atlas-services-connections), [services.conversation](services.md#atlas-services-conversation), [services.desktop](services.md#atlas-services-desktop), [services.flow](services.md#atlas-services-flow), [services.llm_onboarding](services.md#atlas-services-llmonboarding), [services.models](services.md#atlas-services-models), [services.oauth](services.md#atlas-services-oauth), [services.onboarding](services.md#atlas-services-onboarding), [services.policies](services.md#atlas-services-policies), [services.preferences](services.md#atlas-services-preferences), [services.search.tool_index](services.md#atlas-services-search-toolindex), [services.servers](services.md#atlas-services-servers), [services.setup](services.md#atlas-services-setup), [services.storage](services.md#atlas-services-storage)

<a id="atlas-infra-db-repositories-base"></a>

### infra.db.repositories._base

[`backend/src/atlas/infra/db/repositories/_base.py`](../../backend/src/atlas/infra/db/repositories/_base.py) · 16 lines

> Shared by the repositories: the base for user-owned data, and the run states that count as unfinished.

#### class `_Owned`

Base for repositories scoped to one user.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/db/repositories/_base.py#L12) | `(s, user_id) → None` | – |

Constants: `UNFINISHED`

Used by: [infra.db.repositories](infra.md#atlas-infra-db-repositories), [infra.db.repositories.connections](infra.md#atlas-infra-db-repositories-connections), [infra.db.repositories.housekeeping](infra.md#atlas-infra-db-repositories-housekeeping), [infra.db.repositories.llm_profiles](infra.md#atlas-infra-db-repositories-llmprofiles), [infra.db.repositories.policies](infra.md#atlas-infra-db-repositories-policies), [infra.db.repositories.runs](infra.md#atlas-infra-db-repositories-runs), [infra.db.repositories.tools](infra.md#atlas-infra-db-repositories-tools)

<a id="atlas-infra-db-repositories-accounts"></a>

### infra.db.repositories.accounts

[`backend/src/atlas/infra/db/repositories/accounts.py`](../../backend/src/atlas/infra/db/repositories/accounts.py) · 148 lines

> Accounts and sign-in: users, password-reset and email tokens, sessions, desktop devices.

#### class `UserRepo`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/db/repositories/accounts.py#L14) | `(s) → None` | – |
| [`by_email`](../../backend/src/atlas/infra/db/repositories/accounts.py#L17) (async) | `(email) → m.User \| None` | The account with this email, or None. |
| [`by_id`](../../backend/src/atlas/infra/db/repositories/accounts.py#L21) (async) | `(user_id) → m.User \| None` | The account with this id, or None. |
| [`create`](../../backend/src/atlas/infra/db/repositories/accounts.py#L25) (async) | `(**fields) → m.User` | Add an account. |
| [`count`](../../backend/src/atlas/infra/db/repositories/accounts.py#L32) (async) | `() → int` | How many accounts there are. |
| [`first`](../../backend/src/atlas/infra/db/repositories/accounts.py#L36) (async) | `() → m.User \| None` | The oldest admin, else the oldest account. |

#### class `TokenRepo`

Sign-in sessions, refresh tokens, email links and device tokens. Callers pass hashes only.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/db/repositories/accounts.py#L45) | `(s) → None` | – |
| [`add_session`](../../backend/src/atlas/infra/db/repositories/accounts.py#L49) (async) | `(user_id, **fields) → m.AuthSession` | Start a sign-in session for this account. |
| [`session`](../../backend/src/atlas/infra/db/repositories/accounts.py#L56) (async) | `(session_id) → m.AuthSession \| None` | A sign-in session by id, or None. |
| [`sessions`](../../backend/src/atlas/infra/db/repositories/accounts.py#L60) (async) | `(user_id) → list[m.AuthSession]` | This account's live sessions, most recently used first. |
| [`end_sessions`](../../backend/src/atlas/infra/db/repositories/accounts.py#L68) (async) | `(user_id, reason, *, session_id, keep) → int` | End one session (session_id) or all of a user's sessions, optionally keeping one. |
| [`add_refresh`](../../backend/src/atlas/infra/db/repositories/accounts.py#L80) (async) | `(token_hash, session_id, user_id, expires_at) → None` | Store a refresh token (its hash) for a session. |
| [`refresh_token`](../../backend/src/atlas/infra/db/repositories/accounts.py#L85) (async) | `(token_hash) → m.RefreshToken \| None` | A stored refresh token by its hash, or None. |
| [`use_refresh`](../../backend/src/atlas/infra/db/repositories/accounts.py#L89) (async) | `(token_hash, when) → bool` | Marks the token used. Atomic, so two requests racing with one token can't both win. |
| [`purge_expired`](../../backend/src/atlas/infra/db/repositories/accounts.py#L96) (async) | `(before) → None` | Delete refresh tokens, sessions and email tokens that expired before `before`. |
| [`add_email_token`](../../backend/src/atlas/infra/db/repositories/accounts.py#L103) (async) | `(token_hash, user_id, purpose, expires_at) → None` | Store an email link's token (its hash); older unused links for the same purpose stop working. |
| [`use_email_token`](../../backend/src/atlas/infra/db/repositories/accounts.py#L111) (async) | `(token_hash, purpose) → m.EmailToken \| None` | Use an email link's token once: the token if it was unused and unexpired, otherwise None. |
| [`add_device`](../../backend/src/atlas/infra/db/repositories/accounts.py#L123) (async) | `(token_hash, user_id, name, scopes) → m.Device` | Store a device token (its hash), with its name and scopes. |
| [`device`](../../backend/src/atlas/infra/db/repositories/accounts.py#L130) (async) | `(token_hash) → m.Device \| None` | A device token that hasn't been revoked, by its hash, or None. |
| [`devices`](../../backend/src/atlas/infra/db/repositories/accounts.py#L135) (async) | `(user_id) → list[m.Device]` | This account's device tokens that haven't been revoked. |
| [`revoke_devices`](../../backend/src/atlas/infra/db/repositories/accounts.py#L141) (async) | `(user_id, device_id) → int` | Revoke one of this account's device tokens, or all of them; how many were revoked. |

Uses: [infra.db](infra.md#atlas-infra-db)

Used by: [infra.db.repositories](infra.md#atlas-infra-db-repositories)

<a id="atlas-infra-db-repositories-connections"></a>

### infra.db.repositories.connections

[`backend/src/atlas/infra/db/repositories/connections.py`](../../backend/src/atlas/infra/db/repositories/connections.py) · 90 lines

> Connections to apps: a person's credentials, OAuth sign-ins in progress, and the OAuth apps
> (providers) Atlas signs in through.

#### class `ConnectionRepo(_Owned)`

| Name | Arguments | What it does |
|---|---|---|
| [`list`](../../backend/src/atlas/infra/db/repositories/connections.py#L16) (async) | `() → list[m.Connection]` | This person's app connections. |
| [`upsert`](../../backend/src/atlas/infra/db/repositories/connections.py#L20) (async) | `(auth_ref, **fields) → m.Connection` | Add or update this person's connection to an app. |
| [`delete`](../../backend/src/atlas/infra/db/repositories/connections.py#L33) (async) | `(auth_ref) → None` | Delete this person's connection to an app. |
| [`get`](../../backend/src/atlas/infra/db/repositories/connections.py#L38) (async) | `(auth_ref) → m.Connection \| None` | This person's connection to an app, or None. |

#### class `OAuthStateRepo(_Owned)`

| Name | Arguments | What it does |
|---|---|---|
| [`create`](../../backend/src/atlas/infra/db/repositories/connections.py#L45) (async) | `(state, auth_ref, verifier, scopes) → None` | Record a sign-in that's starting (its state, PKCE verifier and scopes), to check when the browser comes back. |
| [`peek`](../../backend/src/atlas/infra/db/repositories/connections.py#L51) (async) | `(s, state) → m.OAuthState \| None` | Which sign-in this was, without using it up (for a callback that came back with an error). |
| [`consume`](../../backend/src/atlas/infra/db/repositories/connections.py#L56) (async) | `(s, state, max_age_s) → m.OAuthState \| None` | Single use and short-lived: a replayed or stale callback finds nothing. |

#### class `OAuthProviderRepo`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/db/repositories/connections.py#L67) | `(s) → None` | – |
| [`get`](../../backend/src/atlas/infra/db/repositories/connections.py#L70) (async) | `(auth_ref) → m.OAuthProvider \| None` | How to sign in to an app (its addresses and client), or None. |
| [`list`](../../backend/src/atlas/infra/db/repositories/connections.py#L74) (async) | `() → list[m.OAuthProvider]` | Every app sign-in is set up for. |
| [`upsert`](../../backend/src/atlas/infra/db/repositories/connections.py#L78) (async) | `(auth_ref, **fields) → m.OAuthProvider` | Add or update how to sign in to an app. |

Uses: [infra.db](infra.md#atlas-infra-db), [infra.db.repositories._base](infra.md#atlas-infra-db-repositories-base)

Used by: [infra.db.repositories](infra.md#atlas-infra-db-repositories)

<a id="atlas-infra-db-repositories-housekeeping"></a>

### infra.db.repositories.housekeeping

[`backend/src/atlas/infra/db/repositories/housekeeping.py`](../../backend/src/atlas/infra/db/repositories/housekeeping.py) · 69 lines

> App-wide clean-up queries for the storage service: how much each kind of data takes, and removing what's past
> its keep-for date. Like RunSweep, these work across every account on this computer; the storage service decides
> what to remove, and nothing here touches a run that hasn't finished.

#### class `Housekeeping`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/db/repositories/housekeeping.py#L19) | `(s) → None` | – |
| [`sizes`](../../backend/src/atlas/infra/db/repositories/housekeeping.py#L22) (async) | `() → dict[str, int]` | Bytes of stored data by kind (the database file itself is a little bigger: indexes and free pages). |
| [`slim_runs`](../../backend/src/atlas/infra/db/repositories/housekeeping.py#L34) (async) | `(before, limit) → int` | Finished runs last changed before `before`: their stored tool results go, and their saved state shrinks to what the chat shows (the request, the plan, the reply). Undo and the step-by-step view go with it. |
| [`old_chats`](../../backend/src/atlas/infra/db/repositories/housekeeping.py#L52) (async) | `(before) → list[tuple[str, str]]` | (user id, chat id) of chats untouched since `before` with nothing still working or waiting in them. |
| [`drop_audit`](../../backend/src/atlas/infra/db/repositories/housekeeping.py#L59) (async) | `(before) → int` | Audit entries older than `before`. |
| [`drop_sign_in_attempts`](../../backend/src/atlas/infra/db/repositories/housekeeping.py#L65) (async) | `(before) → int` | Sign-in attempts (OAuth state and PKCE verifier) started before `before`: long finished or abandoned. |

Constants: `SLIM_KEYS`

Uses: [infra.db](infra.md#atlas-infra-db), [infra.db.repositories._base](infra.md#atlas-infra-db-repositories-base)

Used by: [infra.db.repositories](infra.md#atlas-infra-db-repositories)

<a id="atlas-infra-db-repositories-llmprofiles"></a>

### infra.db.repositories.llm_profiles

[`backend/src/atlas/infra/db/repositories/llm_profiles.py`](../../backend/src/atlas/infra/db/repositories/llm_profiles.py) · 46 lines

> The models a person has set up (provider, model, encrypted key).

#### class `LlmProfileRepo(_Owned)`

| Name | Arguments | What it does |
|---|---|---|
| [`list`](../../backend/src/atlas/infra/db/repositories/llm_profiles.py#L14) (async) | `() → list[m.LlmProfile]` | This person's model profiles, oldest first. |
| [`get`](../../backend/src/atlas/infra/db/repositories/llm_profiles.py#L19) (async) | `(profile_id) → m.LlmProfile` | One of this person's model profiles. NotFound if it isn't theirs. |
| [`create`](../../backend/src/atlas/infra/db/repositories/llm_profiles.py#L26) (async) | `(**fields) → m.LlmProfile` | Add a model profile; a default one replaces the previous default for its role. |
| [`delete`](../../backend/src/atlas/infra/db/repositories/llm_profiles.py#L37) (async) | `(profile_id) → None` | Delete one of this person's model profiles. |
| [`default_for`](../../backend/src/atlas/infra/db/repositories/llm_profiles.py#L41) (async) | `(role) → m.LlmProfile \| None` | The profile this person's runs use for a role (main, small, embedding), or None. |

Uses: [core.errors](core.md#atlas-core-errors), [infra.db](infra.md#atlas-infra-db), [infra.db.repositories._base](infra.md#atlas-infra-db-repositories-base)

Used by: [infra.db.repositories](infra.md#atlas-infra-db-repositories)

<a id="atlas-infra-db-repositories-meta"></a>

### infra.db.repositories.meta

[`backend/src/atlas/infra/db/repositories/meta.py`](../../backend/src/atlas/infra/db/repositories/meta.py) · 54 lines

> App-wide values (the catalog version), and the startup job that encrypts rows written before
> encryption.

#### class `MetaRepo`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/db/repositories/meta.py#L13) | `(s) → None` | – |
| [`get`](../../backend/src/atlas/infra/db/repositories/meta.py#L16) (async) | `(key) → str \| None` | An app-wide value by key, or None. |
| [`put`](../../backend/src/atlas/infra/db/repositories/meta.py#L21) (async) | `(key, value) → None` | Set an app-wide value. |
| [`catalog_version`](../../backend/src/atlas/infra/db/repositories/meta.py#L29) (async) | `() → int` | The tool catalog's version number. |
| [`bump_catalog`](../../backend/src/atlas/infra/db/repositories/meta.py#L34) (async) | `() → int` | Increase the tool catalog's version number; the new number. |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`seal_existing`](../../backend/src/atlas/infra/db/repositories/meta.py#L44) (async) | `(s) → None` | Encrypt rows written before these columns were encrypted. Migrations don't have the key, so this runs at startup; once done it finds nothing. |

Uses: [infra.db](infra.md#atlas-infra-db)

Used by: [infra.db.repositories](infra.md#atlas-infra-db-repositories)

<a id="atlas-infra-db-repositories-policies"></a>

### infra.db.repositories.policies

[`backend/src/atlas/infra/db/repositories/policies.py`](../../backend/src/atlas/infra/db/repositories/policies.py) · 52 lines

> A person's rules for what tools may do without asking.

#### class `PolicyRepo(_Owned)`

| Name | Arguments | What it does |
|---|---|---|
| [`rules`](../../backend/src/atlas/infra/db/repositories/policies.py#L14) (async) | `() → list[m.PolicyRow]` | The organisation's rules and this person's own. |
| [`add_rule`](../../backend/src/atlas/infra/db/repositories/policies.py#L19) (async) | `(rule, org) → m.PolicyRow` | Add a rule for this person, or for everyone (`org`). |
| [`delete_rule`](../../backend/src/atlas/infra/db/repositories/policies.py#L26) (async) | `(rule_id) → None` | Delete one of this person's rules. Organisation rules can't be deleted this way. |
| [`grants`](../../backend/src/atlas/infra/db/repositories/policies.py#L33) (async) | `() → list[m.GrantRow]` | The standing permissions this person has given ("allow for this chat", "always"). |
| [`replace_grants`](../../backend/src/atlas/infra/db/repositories/policies.py#L37) (async) | `(grants) → None` | Replace this person's standing permissions with these. |
| [`add_audit`](../../backend/src/atlas/infra/db/repositories/policies.py#L42) (async) | `(entries) → None` | Record decisions the rules made for this person's tool calls. |
| [`audit`](../../backend/src/atlas/infra/db/repositories/policies.py#L47) (async) | `(limit) → list[m.AuditRow]` | The latest decisions the rules made for this person, newest first. |

Uses: [core.errors](core.md#atlas-core-errors), [infra.db](infra.md#atlas-infra-db), [infra.db.repositories._base](infra.md#atlas-infra-db-repositories-base)

Used by: [infra.db.repositories](infra.md#atlas-infra-db-repositories)

<a id="atlas-infra-db-repositories-runs"></a>

### infra.db.repositories.runs

[`backend/src/atlas/infra/db/repositories/runs.py`](../../backend/src/atlas/infra/db/repositories/runs.py) · 207 lines

> Chats and runs: sessions, runs and their saved snapshots, step results, the audit trail, the sweep
> that finds abandoned runs, and memory.

#### class `SessionRepo(_Owned)`

| Name | Arguments | What it does |
|---|---|---|
| [`get`](../../backend/src/atlas/infra/db/repositories/runs.py#L18) (async) | `(session_id) → m.SessionRow \| None` | A chat by id, or None. NotFound if it's someone else's. |
| [`opened`](../../backend/src/atlas/infra/db/repositories/runs.py#L25) (async) | `(session_id, first_message) → None` | A message arrived: the chat exists from now on, named after how it started. |
| [`list`](../../backend/src/atlas/infra/db/repositories/runs.py#L33) (async) | `(limit) → builtins.list[m.SessionRow]` | This person's chats, most recently used first. |
| [`save_summary`](../../backend/src/atlas/infra/db/repositories/runs.py#L39) (async) | `(session_id, summary, until) → None` | Store a chat's rolling summary, and up to when it covers. |
| [`delete`](../../backend/src/atlas/infra/db/repositories/runs.py#L45) (async) | `(session_id) → None` | Delete one of this person's chats. |
| [`get_cache`](../../backend/src/atlas/infra/db/repositories/runs.py#L49) (async) | `(session_id) → dict[str, Any] \| None` | A chat's tool cache (which tools are loaded for it), or None. |
| [`save_cache`](../../backend/src/atlas/infra/db/repositories/runs.py#L58) (async) | `(session_id, cache) → None` | Store a chat's tool cache, creating the chat if needed. |

#### class `RunRepo(_Owned)`

| Name | Arguments | What it does |
|---|---|---|
| [`get`](../../backend/src/atlas/infra/db/repositories/runs.py#L70) (async) | `(run_id) → m.RunRow` | A run by id. NotFound if it isn't this person's. |
| [`create`](../../backend/src/atlas/infra/db/repositories/runs.py#L77) (async) | `(run_id, session_id, request, snapshot) → m.RunRow` | Add a run, queued, with its first snapshot. |
| [`save`](../../backend/src/atlas/infra/db/repositories/runs.py#L85) (async) | `(run_id, status, snapshot) → None` | Store a run's status and snapshot. |
| [`claim`](../../backend/src/atlas/infra/db/repositories/runs.py#L90) (async) | `(run_id, was, now_is) → bool` | Move a run on only if it's still in the state you saw: exactly one job gets to start it. |
| [`list`](../../backend/src/atlas/infra/db/repositories/runs.py#L96) (async) | `(limit) → list[m.RunRow]` | This person's latest runs, newest first. |
| [`in_session`](../../backend/src/atlas/infra/db/repositories/runs.py#L101) (async) | `(session_id, *, after, limit, latest) → builtins.list[m.RunRow]` | Oldest first: the first `limit`, or the last `latest`. |
| [`delete_session`](../../backend/src/atlas/infra/db/repositories/runs.py#L111) (async) | `(session_id) → None` | Delete every run of one of this person's chats. |
| [`busy`](../../backend/src/atlas/infra/db/repositories/runs.py#L115) (async) | `(session_id) → m.RunRow \| None` | A run in this chat that hasn't finished: working, or waiting on the user. A chat does one thing at a time. |
| [`waiting`](../../backend/src/atlas/infra/db/repositories/runs.py#L121) (async) | `() → builtins.list[m.RunRow]` | This person's runs that are waiting on them. |

#### class `ResultRepo`

Large results of a run, by key. Reached only through the run, which is already checked for its owner.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/db/repositories/runs.py#L130) | `(s) → None` | – |
| [`put`](../../backend/src/atlas/infra/db/repositories/runs.py#L133) (async) | `(run_id, key, data, digest) → None` | Store a large step result of a run outside its snapshot (only rewritten when it changed). |
| [`all`](../../backend/src/atlas/infra/db/repositories/runs.py#L141) (async) | `(run_id) → dict[str, Any]` | A run's stored results, by key. |

#### class `AuditTrail(_Owned)`

| Name | Arguments | What it does |
|---|---|---|
| [`add`](../../backend/src/atlas/infra/db/repositories/runs.py#L148) (async) | `(run_id, session_id, events) → None` | Record events in the audit trail, for a run and chat. |
| [`list`](../../backend/src/atlas/infra/db/repositories/runs.py#L155) (async) | `(*, run_id, everyone, limit) → builtins.list[m.AuditEvent]` | Audit events, newest first: this person's, or everyone's; optionally for one run. |

#### class `RunSweep`

Finding runs nobody is working on, across all users. Only the sweeper and job heartbeats use this.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/db/repositories/runs.py#L169) | `(s) → None` | – |
| [`touch`](../../backend/src/atlas/infra/db/repositories/runs.py#L172) (async) | `(run_id) → None` | The run's heartbeat: it's still being worked on. |
| [`abandoned`](../../backend/src/atlas/infra/db/repositories/runs.py#L177) (async) | `(before) → list[m.RunRow]` | Runs being worked on whose heartbeat stopped before `before`: their worker died. |
| [`paused`](../../backend/src/atlas/infra/db/repositories/runs.py#L182) (async) | `() → list[m.RunRow]` | Every run waiting on someone. |
| [`take`](../../backend/src/atlas/infra/db/repositories/runs.py#L186) (async) | `(row, status) → bool` | True for exactly one caller: nothing has touched the row since it was read. |

#### class `MemoryRepo(_Owned)`

| Name | Arguments | What it does |
|---|---|---|
| [`all`](../../backend/src/atlas/infra/db/repositories/runs.py#L195) (async) | `() → dict[str, Any]` | What Atlas remembers for this person, by key. |
| [`set`](../../backend/src/atlas/infra/db/repositories/runs.py#L200) (async) | `(key, value) → None` | Remember a value for this person. |

Uses: [core.errors](core.md#atlas-core-errors), [infra.db](infra.md#atlas-infra-db), [infra.db.repositories._base](infra.md#atlas-infra-db-repositories-base)

Used by: [infra.db.repositories](infra.md#atlas-infra-db-repositories)

<a id="atlas-infra-db-repositories-tools"></a>

### infra.db.repositories.tools

[`backend/src/atlas/infra/db/repositories/tools.py`](../../backend/src/atlas/infra/db/repositories/tools.py) · 136 lines

> Tools and where they come from: MCP servers and the tool catalog.

#### class `McpServerRepo(_Owned)`

| Name | Arguments | What it does |
|---|---|---|
| [`list`](../../backend/src/atlas/infra/db/repositories/tools.py#L16) (async) | `() → list[m.McpServerRow]` | This person's MCP servers. |
| [`get`](../../backend/src/atlas/infra/db/repositories/tools.py#L20) (async) | `(server_id) → m.McpServerRow` | One of this person's servers. NotFound if it isn't theirs. |
| [`by_app`](../../backend/src/atlas/infra/db/repositories/tools.py#L27) (async) | `(app) → m.McpServerRow \| None` | This person's server with this app name, or None. |
| [`create`](../../backend/src/atlas/infra/db/repositories/tools.py#L32) (async) | `(**fields) → m.McpServerRow` | Add a server for this person. |
| [`set_status`](../../backend/src/atlas/infra/db/repositories/tools.py#L39) (async) | `(server_id, status, error, report) → None` | Record a server's status (indexing, ready, needs_sign_in, error), the error, and the report of its tools. |
| [`delete`](../../backend/src/atlas/infra/db/repositories/tools.py#L46) (async) | `(server_id) → None` | Delete one of this person's servers (its tools go with it). |

#### class `ToolRepo`

System tools have owner_id NULL; user tools are only visible to their owner.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/db/repositories/tools.py#L54) | `(s) → None` | – |
| [`visible`](../../backend/src/atlas/infra/db/repositories/tools.py#L57) (async) | `(user_id) → list[m.ToolRow]` | The tools this person can see: built-in, shared and their own, minus the ones they turned off. |
| [`find`](../../backend/src/atlas/infra/db/repositories/tools.py#L66) (async) | `(owner_id, name) → m.ToolRow \| None` | A tool by name, among an owner's tools (or the shared ones, for None). |
| [`get_visible`](../../backend/src/atlas/infra/db/repositories/tools.py#L71) (async) | `(user_id, tool_id) → m.ToolRow` | A tool by id, if this person can see it. NotFound otherwise. |
| [`upsert`](../../backend/src/atlas/infra/db/repositories/tools.py#L78) (async) | `(*, owner_id, name, app, source, card, schema_hash, server_id) → tuple[m.ToolRow, bool]` | Returns (row, changed). `changed` means views must be rebuilt. |
| [`drop_grants`](../../backend/src/atlas/infra/db/repositories/tools.py#L93) (async) | `(owner_id, name) → None` | Drop the standing permissions given for a tool (it changed what it does). |
| [`delete_for_server`](../../backend/src/atlas/infra/db/repositories/tools.py#L98) (async) | `(server_id) → None` | Delete every tool of a server. |
| [`set_user_enabled`](../../backend/src/atlas/infra/db/repositories/tools.py#L102) (async) | `(user_id, tool_id, enabled) → None` | Turn a tool on or off for this person. |
| [`replace_views`](../../backend/src/atlas/infra/db/repositories/tools.py#L112) (async) | `(tool_id, views) → list[m.ToolView]` | Replace the texts a tool is found by. |
| [`views_for`](../../backend/src/atlas/infra/db/repositories/tools.py#L120) (async) | `(tool_ids) → list[m.ToolView]` | The texts these tools are found by. |
| [`missing_embeddings`](../../backend/src/atlas/infra/db/repositories/tools.py#L126) (async) | `(tool_ids, space) → list[m.ToolView]` | These tools' texts that have no embedding yet in this embedding space. |
| [`add_embeddings`](../../backend/src/atlas/infra/db/repositories/tools.py#L132) (async) | `(space, items) → None` | Store embeddings for tool texts, in one embedding space. |

Uses: [core.errors](core.md#atlas-core-errors), [infra.db](infra.md#atlas-infra-db), [infra.db.repositories._base](infra.md#atlas-infra-db-repositories-base)

Used by: [infra.db.repositories](infra.md#atlas-infra-db-repositories)

## atlas/infra/embeddings/

Embedding providers. Each has its own space id, and vectors from different spaces are never compared.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-infra-embeddings) | – |
| [providers.py](#atlas-infra-embeddings-providers) | Embedding providers. Each has a `space` id ("provider:model"); vectors from different spaces are never compared, so users can switch or bring their own embedding model. |

<a id="atlas-infra-embeddings"></a>

### infra.embeddings

[`backend/src/atlas/infra/embeddings/__init__.py`](../../backend/src/atlas/infra/embeddings/__init__.py) · 1 lines

<a id="atlas-infra-embeddings-providers"></a>

### infra.embeddings.providers

[`backend/src/atlas/infra/embeddings/providers.py`](../../backend/src/atlas/infra/embeddings/providers.py) · 134 lines

> Embedding providers. Each has a `space` id ("provider:model"); vectors from different
> spaces are never compared, so users can switch or bring their own embedding model.

#### class `EmbeddingError(Exception)`

#### class `Embedder(Protocol)`

| Name | Arguments | What it does |
|---|---|---|
| [`embed`](../../backend/src/atlas/infra/embeddings/providers.py#L23) (async) | `(texts, kind) → list[list[float]]` | A vector for each text; `kind` says whether they're documents or a search query. |

#### class `HashingEmbedder`

Offline fallback: signed feature hashing of words, word pairs and character trigrams. Captures overlap and spelling variants, not true meaning; configure a real embedding model for semantic search.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/embeddings/providers.py#L32) | `(dim) → None` | – |
| [`embed`](../../backend/src/atlas/infra/embeddings/providers.py#L44) (async) | `(texts, kind) → list[list[float]]` | A vector for each text from hashed words, word pairs and character trigrams: no model needed, but no real meaning either. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_features`](../../backend/src/atlas/infra/embeddings/providers.py#L36) | `(text) → list[str]` | – |

</details>

#### class `_HttpEmbedder`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/embeddings/providers.py#L61) | `(*, base_url, model, api_key, client, provider) → None` | – |

<details><summary>2 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_headers`](../../backend/src/atlas/infra/embeddings/providers.py#L67) | `() → dict[str, str]` | – |
| [`_post`](../../backend/src/atlas/infra/embeddings/providers.py#L70) (async) | `(body) → dict` | – |

</details>

#### class `OpenAICompatEmbedder(_HttpEmbedder)`

OpenAI /v1/embeddings and every server that copies it (Ollama, LM Studio, vLLM, Together, Fireworks, Mistral, Jina, LiteLLM, Azure via a proxy…).

| Name | Arguments | What it does |
|---|---|---|
| [`embed`](../../backend/src/atlas/infra/embeddings/providers.py#L84) (async) | `(texts, kind) → list[list[float]]` | Vectors from an OpenAI-style embeddings API, in batches. |

#### class `VoyageEmbedder(_HttpEmbedder)`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/embeddings/providers.py#L95) | `(*, model, api_key, base_url, client) → None` | – |
| [`embed`](../../backend/src/atlas/infra/embeddings/providers.py#L100) (async) | `(texts, kind) → list[list[float]]` | Vectors from Voyage's embeddings API, in batches, marked as documents or a query. |

#### class `LocalEmbedder`

A real embedding model running on this machine (sentence-transformers, e.g. bge-small): semantic search with no API key and nothing leaving the laptop. Needs the `library` extra.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/embeddings/providers.py#L115) | `(model) → None` | – |
| [`embed`](../../backend/src/atlas/infra/embeddings/providers.py#L125) (async) | `(texts, kind) → list[list[float]]` | Vectors from a sentence-transformers model on this computer (loaded on first use). |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_load`](../../backend/src/atlas/infra/embeddings/providers.py#L119) | `()` | – |

</details>

Uses: [domain.text](domain.md#atlas-domain-text)

Used by: [cli](entry-points.md#atlas-cli), [container](core.md#atlas-container), [integrations.benchmark](integrations-and-plugins.md#atlas-integrations-benchmark), [services.catalog](services.md#atlas-services-catalog), [services.models](services.md#atlas-services-models), [services.onboarding](services.md#atlas-services-onboarding), [services.search.router](services.md#atlas-services-search-router), [services.search.tool_index](services.md#atlas-services-search-toolindex)

## atlas/infra/llm/

Model providers over plain HTTP (no vendor SDKs), the prompts, and the checked shapes every model answer must have.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-infra-llm) | – |
| [base.py](#atlas-infra-llm-base) | LLM interface. Every call returns schema-checked JSON: the model never emits free-form actions. |
| [outputs.py](#atlas-infra-llm-outputs) | What each model call may answer, checked. |
| [prompts.py](#atlas-infra-llm-prompts) | Prompt templates and output schemas. Instruction hierarchy is fixed: system > user > tool data. |
| [providers.py](#atlas-infra-llm-providers) | Bring-your-own-model providers, implemented directly over HTTP (no vendor SDKs): |

<a id="atlas-infra-llm"></a>

### infra.llm

[`backend/src/atlas/infra/llm/__init__.py`](../../backend/src/atlas/infra/llm/__init__.py) · 1 lines

<a id="atlas-infra-llm-base"></a>

### infra.llm.base

[`backend/src/atlas/infra/llm/base.py`](../../backend/src/atlas/infra/llm/base.py) · 84 lines

> LLM interface. Every call returns schema-checked JSON: the model never emits free-form actions.

#### class `LLMError(Exception)`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/llm/base.py#L9) | `(message, status) → None` | – |

#### class `LLM(Protocol)`

| Name | Arguments | What it does |
|---|---|---|
| [`json`](../../backend/src/atlas/infra/llm/base.py#L17) (async) | `(*, purpose, system, user, schema, small) → dict[str, Any]` | Ask the model, and get an answer as JSON in the given schema. `small` asks the small model, when there is one. |

#### class `ScriptedLLM`

Deterministic LLM for tests and offline demos.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/llm/base.py#L57) | `(script) → None` | – |
| [`json`](../../backend/src/atlas/infra/llm/base.py#L62) (async) | `(*, purpose, system, user, schema, small) → dict[str, Any]` | The scripted answer for this purpose (in order, if there are several), checked against the schema. |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`check_required`](../../backend/src/atlas/infra/llm/base.py#L22) | `(obj, schema) → None` | Light JSON-schema check: object type, required keys, enum values. Raises LLMError. |
| [`parse_json_text`](../../backend/src/atlas/infra/llm/base.py#L35) | `(text) → dict[str, Any]` | Parse a model's JSON answer, tolerating ```json fences and leading prose. |
| [`dumps`](../../backend/src/atlas/infra/llm/base.py#L81) | `(obj) → str` | JSON for a prompt: indented, anything unusual written as text. |

Used by: [infra.llm.outputs](infra.md#atlas-infra-llm-outputs), [infra.llm.providers](infra.md#atlas-infra-llm-providers), [services.assistant](services.md#atlas-services-assistant), [services.conversation](services.md#atlas-services-conversation), [services.models](services.md#atlas-services-models), [services.onboarding](services.md#atlas-services-onboarding), [services.planner](services.md#atlas-services-planner), [services.reactive](services.md#atlas-services-reactive), [services.run.checkpoints](executor.md#atlas-services-run-checkpoints), [services.run.finish](executor.md#atlas-services-run-finish), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.judgment](executor.md#atlas-services-run-judgment), [services.run.state](executor.md#atlas-services-run-state)

<a id="atlas-infra-llm-outputs"></a>

### infra.llm.outputs

[`backend/src/atlas/infra/llm/outputs.py`](../../backend/src/atlas/infra/llm/outputs.py) · 223 lines

> What each model call may answer, checked.
>
> The JSON schemas in prompts.py hold the model while it writes (a grammar on Ollama, tool calling elsewhere). These
> models check what came back: they fix small slips (a string where a list belongs), and refuse anything that would let
> a reply do more than its role allows (a retry without arguments, a patch of ten steps, a pick that isn't a number).
> A reply that fails gets one more try with the problem in front of the model; after that the caller does something
> safe instead, such as skipping the step with a note.

#### class `Out(BaseModel)`

#### class `PlanOut(Out)`

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_text`](../../backend/src/atlas/infra/llm/outputs.py#L54) | `(v) → str` | – |

</details>

#### class `JudgmentOut(Out)`

A reasoning step's answer. Top-level fields other than its decision count as data too (older shape).

| Name | Arguments | What it does |
|---|---|---|
| [`data`](../../backend/src/atlas/infra/llm/outputs.py#L118) | `() → dict[str, Any]` | The judgment's result fields, together with any extra fields the model added. |

<details><summary>6 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_wants`](../../backend/src/atlas/infra/llm/outputs.py#L72) | `() → JudgmentOut` | – |
| [`_steps`](../../backend/src/atlas/infra/llm/outputs.py#L90) | `(v) → list[dict[str, Any]] \| None` | – |
| [`_result`](../../backend/src/atlas/infra/llm/outputs.py#L96) | `(v) → Any` | – |
| [`_skip`](../../backend/src/atlas/infra/llm/outputs.py#L105) | `(v) → list[str]` | – |
| [`_options`](../../backend/src/atlas/infra/llm/outputs.py#L110) | `(v) → list[str]` | – |
| [`_short`](../../backend/src/atlas/infra/llm/outputs.py#L115) | `(v) → str` | – |

</details>

#### class `RepairOut(Out)`

One rethink decision. Each action has to bring what it needs; how it changes the plan is up to it.

<details><summary>5 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_edits`](../../backend/src/atlas/infra/llm/outputs.py#L138) | `(v) → list[dict[str, Any]] \| None` | – |
| [`_options`](../../backend/src/atlas/infra/llm/outputs.py#L143) | `(v) → list[str]` | – |
| [`_short`](../../backend/src/atlas/infra/llm/outputs.py#L148) | `(v) → str \| None` | – |
| [`_nodes`](../../backend/src/atlas/infra/llm/outputs.py#L153) | `(v) → list[dict[str, Any]] \| None` | – |
| [`_brings_what_it_needs`](../../backend/src/atlas/infra/llm/outputs.py#L157) | `() → RepairOut` | – |

</details>

#### class `AnswerOut(Out)`

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_reply`](../../backend/src/atlas/infra/llm/outputs.py#L189) | `(v) → str` | – |

</details>

#### class `SummaryOut(Out)`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`structured`](../../backend/src/atlas/infra/llm/outputs.py#L200) (async) | `(llm, out, *, purpose, system, user, schema, small) → tuple[T, int]` | The reply as `out`, and how many model calls it took (1, or 2 after one corrected try). Raises LLMError when the second try is wrong too. |
| [`room`](../../backend/src/atlas/infra/llm/outputs.py#L217) | `(llm, *fixed) → int` | Characters left for data in a prompt, after the parts that are always there. Small local models read little (8,192 tokens by default): a prompt longer than that is cut without warning, possibly the rules at its start. |

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_dicts`](../../backend/src/atlas/infra/llm/outputs.py#L29) | `(v) → list[dict[str, Any]]` | – |
| [`_texts`](../../backend/src/atlas/infra/llm/outputs.py#L37) | `(v, limit) → list[str]` | – |

</details>

Constants: `DEFAULT_PROMPT_CHARS`, `MIN_ROOM`, `MAX_PATCH_STEPS`, `MAX_EDITS`, `T`

Uses: [infra.llm.base](infra.md#atlas-infra-llm-base)

Used by: [services.conversation](services.md#atlas-services-conversation), [services.planner](services.md#atlas-services-planner), [services.reactive](services.md#atlas-services-reactive), [services.run.checkpoints](executor.md#atlas-services-run-checkpoints), [services.run.finish](executor.md#atlas-services-run-finish), [services.run.judgment](executor.md#atlas-services-run-judgment)

<a id="atlas-infra-llm-prompts"></a>

### infra.llm.prompts

[`backend/src/atlas/infra/llm/prompts.py`](../../backend/src/atlas/infra/llm/prompts.py) · 186 lines

> Prompt templates and output schemas. Instruction hierarchy is fixed: system > user > tool data.

Constants: `HIERARCHY`, `PLANNER_SYSTEM`, `NODES_SCHEMA`, `PLAN_SCHEMA`, `JUDGMENT_SYSTEM`, `EDITS_SCHEMA`, `JUDGMENT_SCHEMA`, `ANSWER_SYSTEM`, `ANSWER_SCHEMA`, `SUMMARY_SYSTEM`, `SUMMARY_SCHEMA`, `REPAIR_SYSTEM`, `REPAIR_SCHEMA`, `ENRICH_SYSTEM`, `ENRICH_SCHEMA`

Used by: [services.conversation](services.md#atlas-services-conversation), [services.onboarding](services.md#atlas-services-onboarding), [services.planner](services.md#atlas-services-planner), [services.reactive](services.md#atlas-services-reactive), [services.run.checkpoints](executor.md#atlas-services-run-checkpoints), [services.run.finish](executor.md#atlas-services-run-finish), [services.run.judgment](executor.md#atlas-services-run-judgment)

<a id="atlas-infra-llm-providers"></a>

### infra.llm.providers

[`backend/src/atlas/infra/llm/providers.py`](../../backend/src/atlas/infra/llm/providers.py) · 336 lines

> Bring-your-own-model providers, implemented directly over HTTP (no vendor SDKs):
>
> - anthropic           Messages API (api.anthropic.com or a compatible proxy); the fixed system prompt is
>                       marked for prompt caching
> - openai              Chat Completions on api.openai.com
> - openai_compatible   any server speaking the Chat Completions API: Groq, Mistral, DeepSeek, Together,
>                       Fireworks, xAI, OpenRouter, LiteLLM, Azure OpenAI, Bedrock's OpenAI endpoint,
>                       LM Studio, llama.cpp, vLLM, Jan, …
> - ollama              Ollama's own /api/chat with JSON-schema structured output (better than its
>                       OpenAI shim for local models), plus model management in services/llm_onboarding
> - gemini              Google AI Studio's generateContent with JSON output (key from aistudio.google.com)
> - vertex              Vertex AI's OpenAI-compatible endpoint, signed in with a service-account JSON key:
>                       Atlas signs a JWT, exchanges it for a 1-hour access token and renews it as needed
>
> Structured output: `tools` mode forces a single tool whose input schema is the requested
> schema (most reliable); `json` mode asks for a bare JSON object (for models without tool support).

#### class `ModelConfig`

| Name | Arguments | What it does |
|---|---|---|
| [`url`](../../backend/src/atlas/infra/llm/providers.py#L55) | `() → str` | The provider's base address: the one configured, or the provider's default. |
| [`headers`](../../backend/src/atlas/infra/llm/providers.py#L62) | `() → dict[str, str]` | The HTTP headers for the provider: its key, its version header, and any extra headers. |

#### class `ServiceAccountToken`

Google service-account sign-in (OAuth 2.0 JWT bearer grant), cached until near expiry.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/llm/providers.py#L82) | `(key_json, client) → None` | – |
| [`get`](../../backend/src/atlas/infra/llm/providers.py#L91) (async) | `() → str` | An access token from the service account, renewed shortly before it expires. |

#### class `ChatProvider`

One configured model. `json()` returns a schema-checked dict.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/llm/providers.py#L113) | `(cfg, client, retry_delay, max_retry_after) → None` | – |
| [`json`](../../backend/src/atlas/infra/llm/providers.py#L123) (async) | `(*, system, user, schema, purpose) → dict[str, Any]` | Ask the model for a JSON answer in the schema, the provider's own way (tool calling, or JSON mode), and keep its token counts. |
| [`prompt_chars`](../../backend/src/atlas/infra/llm/providers.py#L234) | `() → int` | Roughly how much prompt this model reads in full (about 3 characters a token, room kept for the answer). |

<details><summary>8 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_headers`](../../backend/src/atlas/infra/llm/providers.py#L148) (async) | `() → dict[str, str]` | – |
| [`_wait`](../../backend/src/atlas/infra/llm/providers.py#L154) | `(r, attempt) → float` | How long to wait before asking again. A provider that says when (Retry-After, in seconds or as a date) is believed, up to `max_retry_after`: free plans cap requests per minute, and a pause of a second or two never outlasts that. A rate limit with no hint waits 2, 4, 8, 16, 32 seconds; other errors 1 and 2. |
| [`_post`](../../backend/src/atlas/infra/llm/providers.py#L171) (async) | `(path, body) → dict[str, Any]` | – |
| [`_anthropic`](../../backend/src/atlas/infra/llm/providers.py#L193) (async) | `(system, user, schema, purpose) → dict[str, Any]` | – |
| [`_openai_tools`](../../backend/src/atlas/infra/llm/providers.py#L207) (async) | `(system, user, schema, purpose) → dict[str, Any]` | – |
| [`_openai_json`](../../backend/src/atlas/infra/llm/providers.py#L224) (async) | `(system, user, schema) → dict[str, Any]` | – |
| [`_ollama`](../../backend/src/atlas/infra/llm/providers.py#L240) (async) | `(system, user, schema) → dict[str, Any]` | Ollama's native chat with `format` = the JSON schema (structured outputs). A prompt longer than the context window would be cut silently, maybe the rules at its start, so it's refused instead. |
| [`_gemini`](../../backend/src/atlas/infra/llm/providers.py#L257) (async) | `(system, user, schema) → dict[str, Any]` | Gemini's generateContent asking for JSON; the schema goes in the instructions, which works across model versions (Gemini's own responseSchema accepts only a subset of JSON Schema). |

</details>

#### class `RoleLLM`

Implements the LLM protocol for one user: `main` for planning, `small` for judgment, repair and enrichment (falls back to main when no small model is configured). `fallbacks` are tried in order when a model is unreachable, rate-limited or refusing the key.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/llm/providers.py#L301) | `(main, small, fallbacks) → None` | – |
| [`json`](../../backend/src/atlas/infra/llm/providers.py#L312) (async) | `(*, purpose, system, user, schema, small) → dict[str, Any]` | Ask the main or small model; if it's down, rate-limited or refusing its key, try the fallbacks in order. |

#### Functions

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_usage`](../../backend/src/atlas/infra/llm/providers.py#L274) | `(data) → dict[str, Any]` | Tokens in and out, from whichever shape the provider uses; Ollama also says where the time went. |
| [`_with_schema`](../../backend/src/atlas/infra/llm/providers.py#L290) | `(system, schema) → str` | – |

</details>

Constants: `DEFAULT_BASE`, `RETRY_STATUS`, `MAX_RATE_LIMIT_TRIES`, `OPENAI_SHAPED`

Uses: [infra.llm.base](infra.md#atlas-infra-llm-base)

Used by: [cli](entry-points.md#atlas-cli), [services.models](services.md#atlas-services-models)

## atlas/infra/queue/

Background jobs, run as tasks in the app's own process. Jobs for one run never overlap.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-infra-queue) | – |
| [jobs.py](#atlas-infra-queue-jobs) | Background job queue: jobs run as asyncio tasks in Atlas's own process. Jobs for the same run never overlap. |

<a id="atlas-infra-queue"></a>

### infra.queue

[`backend/src/atlas/infra/queue/__init__.py`](../../backend/src/atlas/infra/queue/__init__.py) · 1 lines

<a id="atlas-infra-queue-jobs"></a>

### infra.queue.jobs

[`backend/src/atlas/infra/queue/jobs.py`](../../backend/src/atlas/infra/queue/jobs.py) · 47 lines

> Background job queue: jobs run as asyncio tasks in Atlas's own process. Jobs for the same run never overlap.

#### class `JobQueue(Protocol)`

| Name | Arguments | What it does |
|---|---|---|
| [`enqueue`](../../backend/src/atlas/infra/queue/jobs.py#L15) (async) | `(job, *, wait) → None` | Run a job in the background; with `wait`, return once it's done. |

#### class `InProcessQueue`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/infra/queue/jobs.py#L20) | `(handler) → None` | – |
| [`enqueue`](../../backend/src/atlas/infra/queue/jobs.py#L33) (async) | `(job, *, wait) → None` | Run a job as a task in this process (or now, with `wait`). Jobs for the same run take turns. |
| [`drain`](../../backend/src/atlas/infra/queue/jobs.py#L42) (async) | `() → None` | Wait for every job still running. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_run`](../../backend/src/atlas/infra/queue/jobs.py#L25) (async) | `(job) → None` | – |

</details>

Uses: [core.logging](core.md#atlas-core-logging)

Used by: [api.app](entry-points.md#atlas-api-app), [container](core.md#atlas-container), [services.assistant](services.md#atlas-services-assistant), [services.servers](services.md#atlas-services-servers)
