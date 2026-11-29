# Integrations and plugins

Outside catalogs and built-in tools. Generated from the code by `docs/code-map/build.py`: edit the code's docstrings, or `docs/code-map/guide.json`, not this page.

[All reference pages](README.md) · [Code map](../code-map/index.html)

## atlas/integrations/

Outside catalogs: importing ACI.dev's tools, the official MCP Registry client, and the tool-discovery benchmark.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-integrations) | Importers that turn third-party integration catalogs into Atlas tool cards. |
| [aci.py](#atlas-integrations-aci) | Import ACI.dev's integration catalog (Apache 2.0, github.com/aipotheosis-labs/aci) as Atlas tools. |
| [benchmark.py](#atlas-integrations-benchmark) | Discovery benchmark: for realistic requests, where does the right tool land in a registry search? |
| [mcp_registry.py](#atlas-integrations-mcpregistry) | The official MCP Registry (registry.modelcontextprotocol.io): finding servers, and how to run or reach each one. |

<a id="atlas-integrations"></a>

### integrations

[`backend/src/atlas/integrations/__init__.py`](../../backend/src/atlas/integrations/__init__.py) · 2 lines

> Importers that turn third-party integration catalogs into Atlas tool cards.

Used by: [cli](entry-points.md#atlas-cli)

<a id="atlas-integrations-aci"></a>

### integrations.aci

[`backend/src/atlas/integrations/aci.py`](../../backend/src/atlas/integrations/aci.py) · 173 lines

> Import ACI.dev's integration catalog (Apache 2.0, github.com/aipotheosis-labs/aci) as Atlas tools.
>
> ACI describes each app in `apps/<app>/app.json` (auth scheme) and `apps/<app>/functions.json`
> (one entry per function). About 98% of functions are declarative REST calls (method, server
> URL, path, and parameters grouped into path / query / header / body), so Atlas calls the
> vendor's API directly with its own HTTP adapter and the user's credentials. ACI's server is
> not involved. The rest are "connector" functions (custom code inside ACI) and are skipped.
>
> Each function becomes one shared catalog card:
>     name        GITHUB__LIST_STARGAZERS -> github__list_stargazers
>     arguments   the parameters ACI marks visible, flattened; hidden ones keep their defaults
>     risk        from the HTTP method, then name hints (send, delete, pay…); payment apps are
>                 financial, which the policy engine denies by default
>     auth        the app's scheme (API key header/query, OAuth bearer); auth_ref = app name, so a
>                 missing credential triggers the usual "connect <app>" pause
> Descriptions are scanned for tool poisoning before anything is stored.

#### class `ImportReport`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`oauth_provider`](../../backend/src/atlas/integrations/aci.py#L42) | `(app, app_json) → dict[str, Any] \| None` | Sign-in endpoints and default scopes from the app's oauth2 scheme (ACI's client ids are template placeholders, so the operator supplies their own client). |
| [`humanize`](../../backend/src/atlas/integrations/aci.py#L56) | `(function_name) → str` | GITHUB__LIST_STARGAZERS -> 'list stargazers'. |
| [`risk_for`](../../backend/src/atlas/integrations/aci.py#L61) | `(app, method, name, description) → Risk` | An imported tool's risk: from its HTTP method, then its name (payment apps are financial). |
| [`auth_scheme`](../../backend/src/atlas/integrations/aci.py#L74) | `(app_json) → dict[str, Any] \| None` | How an ACI app signs requests (OAuth, or an API key in a header or query), or None. |
| [`flatten`](../../backend/src/atlas/integrations/aci.py#L92) | `(parameters) → tuple[dict[str, Any], dict[str, str], dict[str, dict[str, Any]]]` | ACI's sectioned schema -> (flat JSON schema the planner sees, arg -> section, hidden fixed args). |
| [`cards_from_app`](../../backend/src/atlas/integrations/aci.py#L119) | `(app_json, functions, report) → None` | Tool cards for an ACI app's active, public REST functions, added to the report (others are skipped with the reason). |
| [`load`](../../backend/src/atlas/integrations/aci.py#L159) | `(apps_dir, only) → ImportReport` | Read ACI's `backend/apps` folder (data only; nothing from it is executed). |

Constants: `SECTIONS`, `PAYMENT_APPS`

Uses: [domain.guardrails.poisoning](domain.md#atlas-domain-guardrails-poisoning), [domain.models](domain.md#atlas-domain-models), [services.onboarding](services.md#atlas-services-onboarding)

<a id="atlas-integrations-benchmark"></a>

### integrations.benchmark

[`backend/src/atlas/integrations/benchmark.py`](../../backend/src/atlas/integrations/benchmark.py) · 82 lines

> Discovery benchmark: for realistic requests, where does the right tool land in a registry search?
>
>     hit@1    the top result is right
>     hit@5    in the first five
>     hit@12   in the first twelve (the old menu size, kept as the comparison point; the menu is now 25)
>     MRR      mean reciprocal rank (1.0 = always first)
>
> A miss beyond 12 isn't fatal (scope expansion searches again with the planner's words for the
> gap), but every miss is a description or embedding problem worth reading.

#### class `Result`

| Name | Arguments | What it does |
|---|---|---|
| [`summary`](../../backend/src/atlas/integrations/benchmark.py#L49) | `() → dict[str, Any]` | The scores: how often the right tool came first, in the top 5 and top 12, and the mean reciprocal rank. |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`default_cases`](../../backend/src/atlas/integrations/benchmark.py#L27) | `() → list[dict[str, Any]]` | The built-in benchmark requests, each with the tool that should be found. |
| [`load_cases`](../../backend/src/atlas/integrations/benchmark.py#L32) | `(path) → list[dict[str, Any]]` | Benchmark cases from a file, or the built-in ones. |
| [`run`](../../backend/src/atlas/integrations/benchmark.py#L57) (async) | `(s, catalog, index, embedder, cases, user_id, depth) → Result` | Run the benchmark: search the registry for each request and score where the right tool lands. |

Uses: [infra.embeddings.providers](infra.md#atlas-infra-embeddings-providers), [services.catalog](services.md#atlas-services-catalog), [services.search.tool_index](services.md#atlas-services-search-toolindex)

<a id="atlas-integrations-mcpregistry"></a>

### integrations.mcp_registry

[`backend/src/atlas/integrations/mcp_registry.py`](../../backend/src/atlas/integrations/mcp_registry.py) · 199 lines

> The official MCP Registry (registry.modelcontextprotocol.io): finding servers, and how to run or reach each one.
>
> An entry (server.json) lists ways to use a server: `remotes` (an address) and `packages` (a program to run, from npm,
> PyPI or a container image). Each way becomes an option the person can pick. For a package, Atlas builds the command
> itself, pinned to the exact version, from the entry's own arguments; whatever the entry leaves to the person (a
> folder to share, an API key) is asked for. The finished command is shown to the person before anything runs
> (api/v1/tools.py), as the registry's own schema asks of clients, and it never goes through a shell.
>
> Anyone can publish to the registry under a namespace they prove they own (a GitHub account, a domain), so an entry
> is someone's claim, not a review: the person sees whose it is and where its code lives.

#### class `Registry`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/integrations/mcp_registry.py#L30) | `(base_url, http) → None` | – |
| [`search`](../../backend/src/atlas/integrations/mcp_registry.py#L45) (async) | `(q, limit, scan) → list[dict[str, Any]]` | The best matches first. The registry answers in name order (so "fetch" starts with a page of ai.* servers and has the reference one last); up to `scan` matches are read and ranked here. |
| [`entry`](../../backend/src/atlas/integrations/mcp_registry.py#L62) (async) | `(name) → dict[str, Any]` | A server's latest entry in the registry. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_get`](../../backend/src/atlas/integrations/mcp_registry.py#L34) (async) | `(path, params) → Any` | – |

</details>

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`offer`](../../backend/src/atlas/integrations/mcp_registry.py#L68) | `(server, meta) → dict[str, Any]` | An entry as the person sees it: who published it, where its code is, and the ways to use it. |
| [`rank`](../../backend/src/atlas/integrations/mcp_registry.py#L83) | `(o, q) → int` | How well a registry server fits a search: the reference servers first, then name matches, then ones with their code linked. |
| [`suggested_app`](../../backend/src/atlas/integrations/mcp_registry.py#L95) | `(name) → str` | A short app name for the person to keep or change: io.github.acme/notes-mcp -> notes. |
| [`options`](../../backend/src/atlas/integrations/mcp_registry.py#L105) | `(server) → list[dict[str, Any]]` | The ways a registry server can be used here: each remote address and each package, with what's still needed and why one can't be used. |
| [`build_command`](../../backend/src/atlas/integrations/mcp_registry.py#L166) | `(p, given) → tuple[list[str], list[dict[str, Any]]]` | The command that runs this package at its exact version, and what's still to be filled in (each unfilled part shows as <hint> in the command). |
| [`environment`](../../backend/src/atlas/integrations/mcp_registry.py#L188) | `(p, given) → tuple[dict[str, str], list[str]]` | The variables the program gets: fixed ones from the entry, the rest from the person. Returns what's missing. |

<details><summary>2 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_env_inputs`](../../backend/src/atlas/integrations/mcp_registry.py#L137) | `(p) → list[dict[str, Any]]` | – |
| [`_arg`](../../backend/src/atlas/integrations/mcp_registry.py#L143) | `(a, key, given, needs) → list[str]` | One argument on the command line, or what the person has to fill in for it. |

</details>

Constants: `REGISTRY_URL`, `RUNNERS`, `NOT_RUNNABLE`, `_VAR`, `REFERENCE`

Uses: [core.errors](core.md#atlas-core-errors)

Used by: [container](core.md#atlas-container), [services.servers](services.md#atlas-services-servers)

## atlas/plugins/

Optional built-in tools, enabled by settings: laptop control (files, apps, clipboard) and library search.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-plugins) | Optional built-in tool plugins; enable with ATLAS_PLUGINS (e.g. ["atlas.plugins.laptop"]). |
| [laptop.py](#atlas-plugins-laptop) | Laptop control: files, apps, clipboard and system status on the machine Atlas runs on. |
| [library.py](#atlas-plugins-library) | Library search as an Atlas tool, so plans can find files by what's in them. |

<a id="atlas-plugins"></a>

### plugins

[`backend/src/atlas/plugins/__init__.py`](../../backend/src/atlas/plugins/__init__.py) · 2 lines

> Optional built-in tool plugins; enable with ATLAS_PLUGINS (e.g. ["atlas.plugins.laptop"]).

<a id="atlas-plugins-laptop"></a>

### plugins.laptop

[`backend/src/atlas/plugins/laptop.py`](../../backend/src/atlas/plugins/laptop.py) · 681 lines

> Laptop control: files, apps, clipboard and system status on the machine Atlas runs on.
>
> Local mode only; enable with ATLAS_PLUGINS=["atlas.plugins.laptop"]. File tools stay inside
> ATLAS_LAPTOP_ROOT (default: your home folder) and never touch hidden folders, AppData or
> Atlas's own data folder (the keys live there). "Delete" moves to Atlas's trash so it can be
> undone; deleting and closing apps are destructive, so every plan has to ask you first.
>
> Each tool is described the way the planner model sees it (services/menu.py): what it does,
> when to use it and when another tool fits better, every argument, and every field it returns.
> Annotations are evaluated when each tool is defined (no `from __future__ import annotations`), so
> argument descriptions can name the configured Atlas folder.

#### class `Sandbox`

Resolves user/model-supplied paths and refuses anything outside the allowed area.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/plugins/laptop.py#L141) | `(root, data_dir, known) → None` | – |
| [`hint`](../../backend/src/atlas/plugins/laptop.py#L161) | `(p) → str` | For a path that wasn't found: where this computer keeps the standard folder it starts with, if elsewhere. |
| [`path`](../../backend/src/atlas/plugins/laptop.py#L170) | `(raw, *, must_exist) → Path` | A path the laptop tools may use: inside the root folder, never Atlas's data folder, hidden folders or AppData. ToolError otherwise. |
| [`movable`](../../backend/src/atlas/plugins/laptop.py#L185) | `(raw) → Path` | A path that may be moved or deleted: allowed, and not the root folder itself. |
| [`blocked`](../../backend/src/atlas/plugins/laptop.py#L193) | `(name) → bool` | Whether a folder name is off limits (hidden, or a system folder like AppData). |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_layout`](../../backend/src/atlas/plugins/laptop.py#L146) | `(known) → dict[str, str]` | Standard folders that live somewhere other than `<root>/<Name>` on this computer (OneDrive moves Desktop and Documents), as a path relative to the root. Told to the model, never applied behind its back: a path is used exactly as written, so what the model believes and what happens are the same thing. |

</details>

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`xdg_folders`](../../backend/src/atlas/plugins/laptop.py#L101) | `(text, home) → dict[str, Path]` | Linux: the lines of ~/.config/user-dirs.dirs (`XDG_DESKTOP_DIR="$HOME/Escritorio"`): a desktop can be renamed. |
| [`known_folders`](../../backend/src/atlas/plugins/laptop.py#L111) | `() → dict[str, Path]` | Where this person's Desktop, Documents, ... really are, on whatever computer this is. Windows lets them be moved, and OneDrive does it by default: "Desktop" is then not a folder of the home folder at all. Linux can rename them. macOS keeps them in the home folder (iCloud makes them links there), so there's nothing to look up. |
| [`register`](../../backend/src/atlas/plugins/laptop.py#L225) | `(container) → Sandbox` | The plugin's entry point: the laptop tools, in local mode only, kept inside the root folder. |
| [`register_tools`](../../backend/src/atlas/plugins/laptop.py#L235) | `(reg, box) → None` | Register the laptop tools: files and folders, apps, the clipboard and system status. |

<details><summary>8 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_words`](../../backend/src/atlas/plugins/laptop.py#L53) | `(text) → str` | Spaces, underscores, dashes and dots all read as a gap between words: "patent_application-draft" and "patent application draft" are the same words. |
| [`_has_word`](../../backend/src/atlas/plugins/laptop.py#L59) | `(name, word) → bool` | A word of the query is in the name, or its singular is ("drafts" finds "draft"). |
| [`_name_matches`](../../backend/src/atlas/plugins/laptop.py#L64) | `(name, query) → bool` | Part of the name as typed, or every word of the query somewhere in the name, in any order. A query with an extension ("109.pdf") is a file name: only that, as typed. |
| [`_closeness`](../../backend/src/atlas/plugins/laptop.py#L75) | `(name, query) → int` | 0 for the exact name, 1 for the name without its extension, 2 when it starts with the query, 3 when it has the query's words in order, 4 when it has them in some other order. |
| [`_runnable`](../../backend/src/atlas/plugins/laptop.py#L89) | `(p) → bool` | Windows ignores trailing dots and spaces, and a colon starts an alternate stream: `a.bat.` and `a.bat:x` run too. |
| [`_run`](../../backend/src/atlas/plugins/laptop.py#L198) (async) | `(cmd, stdin) → str` | – |
| [`_ps`](../../backend/src/atlas/plugins/laptop.py#L213) | `(script) → list[str]` | – |
| [`_entry`](../../backend/src/atlas/plugins/laptop.py#L218) | `(p) → dict[str, Any]` | – |

</details>

Constants: `BLOCKED_DIRS`, `PROTECTED_APPS`, `RUNNABLE`, `MOVABLE`, `APP_NAME`, `MAX_CANDIDATES`, `ENTRY`, `XDG`

Uses: [domain.models](domain.md#atlas-domain-models), [infra.adapters.native](infra.md#atlas-infra-adapters-native), [infra.system](infra.md#atlas-infra-system)

<a id="atlas-plugins-library"></a>

### plugins.library

[`backend/src/atlas/plugins/library.py`](../../backend/src/atlas/plugins/library.py) · 90 lines

> Library search as an Atlas tool, so plans can find files by what's in them.
>
> Local mode only; enable with ATLAS_PLUGINS=["atlas.plugins.library"] (on by default in single-user mode).
> Folders are chosen in the app (Library screen) or seeded from ATLAS_LIBRARY_ROOTS; indexing runs in the
> background (atlas.library.manager). Results carry absolute paths, which chain into the laptop tools.

#### class `_Tools`

What the tools need: the shared Library, with a clear error when there is none yet.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/plugins/library.py#L19) | `(manager) → None` | – |
| [`get`](../../backend/src/atlas/plugins/library.py#L22) | `() → Any` | The library, once it has folders and its models can load. ToolError otherwise, saying what to do. |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`register`](../../backend/src/atlas/plugins/library.py#L32) | `(container) → LibraryManager` | The plugin's entry point: the file library and its tools, in local mode only. |
| [`register_tools`](../../backend/src/atlas/plugins/library.py#L45) | `(reg, lazy) → None` | Register the library's tools: search files by content, and the indexing status. |

Uses: [infra.adapters.native](infra.md#atlas-infra-adapters-native), [library.manager](library.md#atlas-library-manager)
