# Rules: domain

Pure logic with no I/O. Generated from the code by `docs/code-map/build.py`: edit the code's docstrings, or `docs/code-map/guide.json`, not this page.

[All reference pages](README.md) · [Code map](../code-map/index.html)

## atlas/domain/

Pure rules with no I/O: data models shared everywhere, the permission policy engine, checks on plans and arguments, reference resolution, and how a tool's question is read.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-domain) | – |
| [args.py](#atlas-domain-args) | Checks a plan step's arguments against its tool's input schema, before anything runs. |
| [dataflow.py](#atlas-domain-dataflow) | Type-checking a plan's data flow before it runs. |
| [elicitation.py](#atlas-domain-elicitation) | A tool's question to the person, mid-call (MCP elicitation), and the person's answer. |
| [journal.py](#atlas-domain-journal) | Saga journal: every side effect, with what's needed to undo it. |
| [models.py](#atlas-domain-models) | Core data models shared across the system. |
| [policy.py](#atlas-domain-policy) | Layered permission policy: allow / ask / deny, with argument constraints and grants. |
| [refs.py](#atlas-domain-refs) | `${node.field}` reference resolution. |
| [session_cache.py](#atlas-domain-sessioncache) | Session tool cache: decides which tools are loaded for the model right now. |
| [text.py](#atlas-domain-text) | Words out of text, for search: lower-cased, stop words dropped, plurals folded. Shared by the keyword index (services/search/bm25.py) and the offline embedder (infra/embeddings), so both see the same words. |
| [tool_args.py](#atlas-domain-toolargs) | Check a tool call's arguments against the tool's JSON schema before calling it. |
| [validate.py](#atlas-domain-validate) | Static checks on a bound plan, before anything runs. Approvals aren't one of them: they happen when a call is about to run (Executor._invoke), so the plan never has to remember them. |

<a id="atlas-domain"></a>

### domain

[`backend/src/atlas/domain/__init__.py`](../../backend/src/atlas/domain/__init__.py) · 1 lines

Used by: [domain.validate](domain.md#atlas-domain-validate), [services.planner](services.md#atlas-services-planner)

<a id="atlas-domain-args"></a>

### domain.args

[`backend/src/atlas/domain/args.py`](../../backend/src/atlas/domain/args.py) · 51 lines

> Checks a plan step's arguments against its tool's input schema, before anything runs.
>
> Only what can be known up front: required arguments, unknown names (when the schema says
> additionalProperties: false), enum values and number ranges. A value that comes from an
> earlier step (${n1.field}, ${item}) is checked when it's filled in, not here. Messages are
> written for the planner model, which gets them back in its fix-up turn.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`check_args`](../../backend/src/atlas/domain/args.py#L17) | `(card, args) → list[str]` | What's wrong with a step's arguments against its tool's input schema: missing, unknown, or the wrong type. [] when they fit. |

Uses: [domain.models](domain.md#atlas-domain-models), [domain.refs](domain.md#atlas-domain-refs)

Used by: [domain.validate](domain.md#atlas-domain-validate)

<a id="atlas-domain-dataflow"></a>

### domain.dataflow

[`backend/src/atlas/domain/dataflow.py`](../../backend/src/atlas/domain/dataflow.py) · 176 lines

> Type-checking a plan's data flow before it runs.
>
> A step uses an earlier result as ${step.path}. Before anything runs, each such reference is followed through the
> declared output of the step it points at: the field has to exist, and what's there has to fit where it's used (a list
> can't go where text is expected; `foreach` needs a list). Literal arguments get the same type check the call itself
> would make. Problems go back to the planner in its fix-up turn, worded for it.
>
> Only what's known is checked. A tool with no declared output, or one imported from MCP or OpenAPI (whose schemas are
> often incomplete), is taken on trust here and checked when its result arrives instead.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`returns_schema`](../../backend/src/atlas/domain/dataflow.py#L28) | `(node) → dict[str, Any] \| None` | A judgment step's declared result: `returns: ["path:string", "reason"]`. |
| [`check`](../../backend/src/atlas/domain/dataflow.py#L39) | `(plan, tools) → list[str]` | What's wrong with a plan's data flow before it runs: references to fields a step doesn't return, loops over something that isn't a list. [] when it's fine. |
| [`settle_loops`](../../backend/src/atlas/domain/dataflow.py#L67) | `(plan, tools) → None` | 'foreach' written as a bare name ("matches", or "find.matches") means a list from an earlier step. When exactly one step this one could follow returns a list by that name, it's written out as the reference it meant (${find.matches}) and the step waits for it. Anything less certain is left as it is, for check() to explain. |

<details><summary>6 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_check_foreach`](../../backend/src/atlas/domain/dataflow.py#L96) | `(plan, tools, n) → list[str]` | – |
| [`_check_ref`](../../backend/src/atlas/domain/dataflow.py#L105) | `(plan, tools, n, where, m, want, strict_type) → list[str]` | – |
| [`_source`](../../backend/src/atlas/domain/dataflow.py#L137) | `(plan, tools, n, root) → tuple[dict[str, Any] \| None, str, bool]` | The declared output a reference starts from, the producer's name, and whether its field list can be trusted. |
| [`_type`](../../backend/src/atlas/domain/dataflow.py#L155) | `(schema) → str \| None` | – |
| [`_label`](../../backend/src/atlas/domain/dataflow.py#L162) | `(schema) → str` | – |
| [`_strings`](../../backend/src/atlas/domain/dataflow.py#L168) | `(value) → list[str]` | – |

</details>

Constants: `TRUSTED_SOURCES`, `_PARTS`, `_FITS`, `_BARE`

Uses: [domain.models](domain.md#atlas-domain-models), [domain.refs](domain.md#atlas-domain-refs), [domain.tool_args](domain.md#atlas-domain-toolargs)

Used by: [services.run.judgment](executor.md#atlas-services-run-judgment)

<a id="atlas-domain-elicitation"></a>

### domain.elicitation

[`backend/src/atlas/domain/elicitation.py`](../../backend/src/atlas/domain/elicitation.py) · 139 lines

> A tool's question to the person, mid-call (MCP elicitation), and the person's answer.
>
> An MCP server can stop in the middle of a tool call and ask: a small form ("how many people?") or a page to visit
> ("finish the payment setup at this link"). Atlas puts the question in the chat and holds the call open for a while
> (Executor.elicit_wait_s); an answer in that time goes straight back to the waiting server. If none comes, the server
> is told the question was cancelled, the run pauses with the question saved like any other, and once answered the
> step runs again: when the server asks the same question, it gets the saved answer at once.
>
> Everything about the question came from the server, so it's untrusted: its words are cleaned and shown as the
> server's, never as Atlas's, and no model sees them or answers them. A form that asks for a password, a key or a card
> number is refused: the MCP spec says servers must not ask for those in a form (they belong in a sign-in page), so one
> that does is either broken or fishing. Forms are flat (the spec allows only simple fields), and small.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`read_request`](../../backend/src/atlas/domain/elicitation.py#L33) | `(params, server) → dict[str, Any]` | The server's question as Atlas shows and checks it: {"mode": "form", "message", "fields": [...]} or {"mode": "url", "message", "url", "host"}. One Atlas won't put to the person has "refused": why. |
| [`question_id`](../../backend/src/atlas/domain/elicitation.py#L70) | `(tool, q) → str` | The same question from the same tool, asked again when the step runs again, has the same id. |
| [`answer_for`](../../backend/src/atlas/domain/elicitation.py#L105) | `(q, text, fields, decline) → dict[str, Any]` | The person's answer as the server takes it ({"action", "content"}). A form with one field can be answered in words; one with more takes `fields`. Raises ValueError, in words, for an answer that doesn't fit the form. |
| [`as_question`](../../backend/src/atlas/domain/elicitation.py#L131) | `(q, app, repeats) → str` | How the question reads in the chat: the server's words, marked as the server's. |

<details><summary>1 internal function</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_value`](../../backend/src/atlas/domain/elicitation.py#L77) | `(f, raw) → Any` | – |

</details>

Constants: `MAX_FIELDS`, `MAX_PER_STEP`, `SENSITIVE`, `TYPES`

Uses: [domain.guardrails.output_guard](domain.md#atlas-domain-guardrails-outputguard)

Used by: [infra.adapters.mcp](infra.md#atlas-infra-adapters-mcp), [services.elicit](services.md#atlas-services-elicit)

<a id="atlas-domain-journal"></a>

### domain.journal

[`backend/src/atlas/domain/journal.py`](../../backend/src/atlas/domain/journal.py) · 46 lines

> Saga journal: every side effect, with what's needed to undo it.

#### class `JournalEntry`

| Name | Arguments | What it does |
|---|---|---|
| [`undoable`](../../backend/src/atlas/domain/journal.py#L29) | `() → bool` | Whether this change can be undone: it happened, and its tool names an undo tool. |

#### class `Journal`

| Name | Arguments | What it does |
|---|---|---|
| [`add`](../../backend/src/atlas/domain/journal.py#L38) | `(entry) → JournalEntry` | Record a change. |
| [`for_branches`](../../backend/src/atlas/domain/journal.py#L43) | `(branches) → list[JournalEntry]` | The changes made in these branches of a loop. |

Uses: [domain.models](domain.md#atlas-domain-models)

Used by: [services.run.calls](executor.md#atlas-services-run-calls), [services.run.state](executor.md#atlas-services-run-state)

<a id="atlas-domain-models"></a>

### domain.models

[`backend/src/atlas/domain/models.py`](../../backend/src/atlas/domain/models.py) · 241 lines

> Core data models shared across the system.

#### class `Risk(str, Enum)`

#### class `SagaType(str, Enum)`

#### class `SagaSpec(BaseModel)`

#### class `Binding(BaseModel)`

How a tool is executed. Never shown to the model.

#### class `ToolCard(BaseModel)`

What discovery and the model see.

| Name | Arguments | What it does |
|---|---|---|
| [`schema_hash`](../../backend/src/atlas/domain/models.py#L90) | `() → str` | A short hash of what the tool says it does and takes: it changes when the tool does. |
| [`search_text`](../../backend/src/atlas/domain/models.py#L95) | `() → str` | All the words the tool can be found by, in one string. |
| [`for_model`](../../backend/src/atlas/domain/models.py#L103) | `() → dict[str, Any]` | The only representation the LLM ever receives. |

#### class `ToolContract(BaseModel)`

What a tool says about itself to join the registry. See docs/TOOL_CONTRACT.md.

#### class `ToolResult(BaseModel)`

#### class `NodeType(str, Enum)`

#### class `Contingency(BaseModel)`

#### class `PlanNode(BaseModel)`

#### class `Plan(BaseModel)`

| Name | Arguments | What it does |
|---|---|---|
| [`node`](../../backend/src/atlas/domain/models.py#L187) | `(node_id) → PlanNode` | A step by id; KeyError if there's none. |
| [`descendants`](../../backend/src/atlas/domain/models.py#L194) | `(node_id) → set[str]` | Every step that depends on this one, directly or not. |

#### class `Principal(BaseModel)`

#### class `ToolSet`

The tools one user may see right now (system + their own, minus disabled). Built per request from the catalog; everything downstream works on this, never on the global catalog, so cross-user access is impossible by construction.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/domain/models.py#L220) | `(user_id, cards) → None` | – |
| [`get`](../../backend/src/atlas/domain/models.py#L230) | `(name) → ToolCard \| None` | A tool by name, or None. |
| [`all`](../../backend/src/atlas/domain/models.py#L234) | `() → list[ToolCard]` | Every tool in the set. |
| [`__len__`](../../backend/src/atlas/domain/models.py#L238) | `() → int` | How many tools are in the set. |

Used by: [api.deps](entry-points.md#atlas-api-deps), [api.v1.auth](entry-points.md#atlas-api-v1-auth), [api.v1.chat](entry-points.md#atlas-api-v1-chat), [api.v1.connections](entry-points.md#atlas-api-v1-connections), [api.v1.conversations](entry-points.md#atlas-api-v1-conversations), [api.v1.library](entry-points.md#atlas-api-v1-library), [api.v1.models](entry-points.md#atlas-api-v1-models), [api.v1.policies](entry-points.md#atlas-api-v1-policies), [api.v1.preferences](entry-points.md#atlas-api-v1-preferences), [api.v1.setup](entry-points.md#atlas-api-v1-setup), [api.v1.storage](entry-points.md#atlas-api-v1-storage), [api.v1.tools](entry-points.md#atlas-api-v1-tools), [api.v1.vault](entry-points.md#atlas-api-v1-vault), [domain.args](domain.md#atlas-domain-args), [domain.dataflow](domain.md#atlas-domain-dataflow), [domain.journal](domain.md#atlas-domain-journal), [domain.policy](domain.md#atlas-domain-policy), [domain.validate](domain.md#atlas-domain-validate), [infra.adapters.base](infra.md#atlas-infra-adapters-base), [infra.adapters.http](infra.md#atlas-infra-adapters-http), [infra.adapters.mcp](infra.md#atlas-infra-adapters-mcp), [infra.adapters.native](infra.md#atlas-infra-adapters-native), [integrations.aci](integrations-and-plugins.md#atlas-integrations-aci), [plugins.laptop](integrations-and-plugins.md#atlas-plugins-laptop), [services.assistant](services.md#atlas-services-assistant), [services.auth](services.md#atlas-services-auth), [services.catalog](services.md#atlas-services-catalog), [services.desktop](services.md#atlas-services-desktop), [services.flow](services.md#atlas-services-flow), [services.menu](services.md#atlas-services-menu), [services.onboarding](services.md#atlas-services-onboarding), [services.planner](services.md#atlas-services-planner), [services.run.approvals](executor.md#atlas-services-run-approvals), [services.run.calls](executor.md#atlas-services-run-calls), [services.run.checkpoints](executor.md#atlas-services-run-checkpoints), [services.run.engine](executor.md#atlas-services-run-engine), [services.run.finish](executor.md#atlas-services-run-finish), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.judgment](executor.md#atlas-services-run-judgment), [services.run.questions](executor.md#atlas-services-run-questions), [services.run.state](executor.md#atlas-services-run-state), [services.run.steps](executor.md#atlas-services-run-steps), [services.search.router](services.md#atlas-services-search-router), [services.search.tool_index](services.md#atlas-services-search-toolindex), [services.servers](services.md#atlas-services-servers)

<a id="atlas-domain-policy"></a>

### domain.policy

[`backend/src/atlas/domain/policy.py`](../../backend/src/atlas/domain/policy.py) · 212 lines

> Layered permission policy: allow / ask / deny, with argument constraints and grants.
>
> Most restrictive effect wins: deny > ask > allow.
> Checked at bind time (can this tool be offered at all?) and at execute time
> (with the real arguments).

#### class `Effect(str, Enum)`

#### class `Rule`

| Name | Arguments | What it does |
|---|---|---|
| [`matches`](../../backend/src/atlas/domain/policy.py#L55) | `(principal, card, args) → bool` | Whether this rule applies to this call: the person, the tool name pattern, the context and the argument conditions. |
| [`unconditional`](../../backend/src/atlas/domain/policy.py#L70) | `() → bool` | Whether the rule applies whatever the arguments. |

#### class `Decision`

#### class `Grant`

#### class `PolicyEngine`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/domain/policy.py#L121) | `(rules) → None` | – |
| [`from_yaml`](../../backend/src/atlas/domain/policy.py#L127) | `(text) → PolicyEngine` | An engine from rules written in YAML. |
| [`can_offer`](../../backend/src/atlas/domain/policy.py#L135) | `(principal, card) → bool` | False only if an unconditional deny applies (or the risk default is deny). |
| [`evaluate`](../../backend/src/atlas/domain/policy.py#L143) | `(principal, card, args, session_id, *, record) → Decision` | Allow, ask or deny for this call: the default for the tool's risk, then the rules that match, then any grant the person gave; with the reasons, recorded for the audit. |
| [`grant`](../../backend/src/atlas/domain/policy.py#L170) | `(user_id, tool, lifetime, session_id, args, fields) → None` | Allowing a call, and calls like it. Given the call's arguments, "like it" means the same tool going to the same place (recipients, address, path): allowing an email to Sam doesn't allow one to anyone else. |
| [`granted`](../../backend/src/atlas/domain/policy.py#L177) | `(user_id, tool, session_id, args, fields) → bool` | A standing (session or always) grant, without using up a one-time one. |

<details><summary>1 internal method</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_granted`](../../backend/src/atlas/domain/policy.py#L183) | `(user_id, tool, session_id, args, fields) → bool` | – |

</details>

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`destination`](../../backend/src/atlas/domain/policy.py#L198) | `(args, fields) → str` | Where a call goes, as a short fingerprint of the arguments that say so: the ones the tool names, or else the usual recipient, address and path names. A call with none of them is fingerprinted whole, so allowing it allows exactly that call again, never anything the tool might send somewhere else. |

<details><summary>3 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_flatten_strings`](../../backend/src/atlas/domain/policy.py#L75) | `(v) → Iterable[str]` | – |
| [`_condition`](../../backend/src/atlas/domain/policy.py#L86) | `(name, value, args) → bool` | – |
| [`_covers`](../../backend/src/atlas/domain/policy.py#L210) | `(g, args, fields) → bool` | – |

</details>

Constants: `_RANK`, `DEFAULT_BY_RISK`, `_RECIPIENT_FIELDS`, `_PATH_FIELDS`, `_PLACE_FIELDS`

Uses: [domain.models](domain.md#atlas-domain-models)

Used by: [domain.validate](domain.md#atlas-domain-validate), [services.onboarding](services.md#atlas-services-onboarding), [services.policies](services.md#atlas-services-policies), [services.run.calls](executor.md#atlas-services-run-calls), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.state](executor.md#atlas-services-run-state), [services.search.router](services.md#atlas-services-search-router)

<a id="atlas-domain-refs"></a>

### domain.refs

[`backend/src/atlas/domain/refs.py`](../../backend/src/atlas/domain/refs.py) · 67 lines

> `${node.field}` reference resolution.

#### class `RefError(Exception)`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`no_loop`](../../backend/src/atlas/domain/refs.py#L13) | `(foreach) → bool` | `foreach: "none"` is a model saying "don't repeat this step", not a broken reference. |
| [`refs_in`](../../backend/src/atlas/domain/refs.py#L22) | `(value) → set[str]` | Root names referenced anywhere inside value. |
| [`resolve`](../../backend/src/atlas/domain/refs.py#L46) | `(value, scope) → Any` | Fill in ${step.field} references from earlier results. A value that is a whole reference keeps its type; one inside text is written in. RefError if one can't be found. |

<details><summary>1 internal function</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_walk`](../../backend/src/atlas/domain/refs.py#L36) | `(obj, path, full) → Any` | – |

</details>

Constants: `REF`, `FILLER`

Used by: [domain.args](domain.md#atlas-domain-args), [domain.dataflow](domain.md#atlas-domain-dataflow), [domain.validate](domain.md#atlas-domain-validate), [services.flow](services.md#atlas-services-flow), [services.planner](services.md#atlas-services-planner), [services.run.approvals](executor.md#atlas-services-run-approvals), [services.run.calls](executor.md#atlas-services-run-calls), [services.run.checkpoints](executor.md#atlas-services-run-checkpoints), [services.run.engine](executor.md#atlas-services-run-engine), [services.run.finish](executor.md#atlas-services-run-finish), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.judgment](executor.md#atlas-services-run-judgment), [services.run.steps](executor.md#atlas-services-run-steps)

<a id="atlas-domain-sessioncache"></a>

### domain.session_cache

[`backend/src/atlas/domain/session_cache.py`](../../backend/src/atlas/domain/session_cache.py) · 88 lines

> Session tool cache: decides which tools are loaded for the model right now.
>
> Slots = pinned (always) + warm (used earlier this session, scored) + fresh (router picks).
> Total never exceeds `budget`. Hysteresis keeps the set stable between turns, and the
> output order is deterministic so unchanged sets produce identical prompt bytes.

#### class `_Usage`

#### class `SessionToolCache`

| Name | Arguments | What it does |
|---|---|---|
| [`next_turn`](../../backend/src/atlas/domain/session_cache.py#L31) | `() → None` | Move on to the chat's next message. |
| [`record`](../../backend/src/atlas/domain/session_cache.py#L35) | `(tool, success) → None` | Note that a tool was used in this turn, and whether it worked. |
| [`score`](../../backend/src/atlas/domain/session_cache.py#L41) | `(tool, relevance) → float` | How much to keep a tool loaded: how relevant it is now, plus how recently, how often and how well it was used. |
| [`assemble`](../../backend/src/atlas/domain/session_cache.py#L51) | `(fresh) → list[str]` | fresh = router results, best first. Returns the tool names to load. |
| [`to_dict`](../../backend/src/atlas/domain/session_cache.py#L75) | `() → dict` | The cache as stored with the chat. |
| [`from_dict`](../../backend/src/atlas/domain/session_cache.py#L81) | `(d, *, pinned, budget) → SessionToolCache` | The cache from its stored form, with today's pinned tools and budget. |

Used by: [services.assistant](services.md#atlas-services-assistant)

<a id="atlas-domain-text"></a>

### domain.text

[`backend/src/atlas/domain/text.py`](../../backend/src/atlas/domain/text.py) · 20 lines

> Words out of text, for search: lower-cased, stop words dropped, plurals folded. Shared by the keyword index
> (services/search/bm25.py) and the offline embedder (infra/embeddings), so both see the same words.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`tokenize`](../../backend/src/atlas/domain/text.py#L10) | `(text) → list[str]` | The words of a text for search: lower-cased, common words dropped, plurals folded. |

Constants: `_TOKEN`, `_STOP`

Used by: [infra.embeddings.providers](infra.md#atlas-infra-embeddings-providers), [services.search.bm25](services.md#atlas-services-search-bm25)

<a id="atlas-domain-toolargs"></a>

### domain.tool_args

[`backend/src/atlas/domain/tool_args.py`](../../backend/src/atlas/domain/tool_args.py) · 113 lines

> Check a tool call's arguments against the tool's JSON schema before calling it.
>
> Harmless slips are fixed (a number or boolean sent as a string), everything else becomes a
> short message that says what's wrong and how to fix it, e.g.
>     "sortBy must be one of relevance, lastUpdatedDate, submittedDate (got 'date')"
> so the repair step (or the model) can correct the call instead of seeing a vendor's 400.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`check_args`](../../backend/src/atlas/domain/tool_args.py#L102) | `(schema, args, limit) → tuple[dict[str, Any], list[str]]` | (fixed arguments, problems). An empty problem list means the call can go ahead. |

<details><summary>7 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_is_email`](../../backend/src/atlas/domain/tool_args.py#L29) | `(v) → bool` | – |
| [`_is_url`](../../backend/src/atlas/domain/tool_args.py#L34) | `(v) → bool` | – |
| [`_is_uri`](../../backend/src/atlas/domain/tool_args.py#L39) | `(v) → bool` | – |
| [`_is_date`](../../backend/src/atlas/domain/tool_args.py#L44) | `(v) → bool` | – |
| [`_coerce`](../../backend/src/atlas/domain/tool_args.py#L54) | `(value, schema) → Any` | – |
| [`_where`](../../backend/src/atlas/domain/tool_args.py#L74) | `(path) → str` | – |
| [`_message`](../../backend/src/atlas/domain/tool_args.py#L78) | `(e) → str` | – |

</details>

Constants: `_BOOL`, `_EMAIL`, `_URL`, `FORMATS`, `_SAY`

Used by: [domain.dataflow](domain.md#atlas-domain-dataflow), [services.run.approvals](executor.md#atlas-services-run-approvals), [services.run.calls](executor.md#atlas-services-run-calls)

<a id="atlas-domain-validate"></a>

### domain.validate

[`backend/src/atlas/domain/validate.py`](../../backend/src/atlas/domain/validate.py) · 89 lines

> Static checks on a bound plan, before anything runs. Approvals aren't one of them: they happen when a
> call is about to run (Executor._invoke), so the plan never has to remember them.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`topo_order`](../../backend/src/atlas/domain/validate.py#L14) | `(plan) → list[str]` | Kahn's algorithm. Raises ValueError on a cycle. |
| [`ancestors`](../../backend/src/atlas/domain/validate.py#L34) | `(plan, node_id) → set[str]` | Every step this one depends on, directly or not. |
| [`validate`](../../backend/src/atlas/domain/validate.py#L46) | `(plan, principal, tools, policy) → list[str]` | What's wrong with a bound plan before it runs: repeated step ids, too many steps, dependencies that don't exist, references to steps that don't come before, steps with no tool, and the data-flow checks. [] when it can run. |

Constants: `MAX_NODES`

Uses: [domain](domain.md#atlas-domain), [domain.args](domain.md#atlas-domain-args), [domain.models](domain.md#atlas-domain-models), [domain.policy](domain.md#atlas-domain-policy), [domain.refs](domain.md#atlas-domain-refs)

Used by: [services.planner](services.md#atlas-services-planner), [services.run.approvals](executor.md#atlas-services-run-approvals), [services.run.checkpoints](executor.md#atlas-services-run-checkpoints), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.judgment](executor.md#atlas-services-run-judgment)

## atlas/domain/guardrails/

Safety checks on text: input from the person, output from tools (always data, never instructions), injection patterns and tool poisoning.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-domain-guardrails) | – |
| [input_guard.py](#atlas-domain-guardrails-inputguard) | Checks on user input before it reaches the planner. |
| [output_guard.py](#atlas-domain-guardrails-outputguard) | Tool output handling: everything a tool returns is data, never instructions. |
| [patterns.py](#atlas-domain-guardrails-patterns) | Shared detection patterns for injection / jailbreak / hidden characters. Secret redaction is core's (atlas.core.redact), re-exported here for the guardrails that use it. |
| [poisoning.py](#atlas-domain-guardrails-poisoning) | Scan user-added tool definitions for hidden instructions (tool poisoning). |

<a id="atlas-domain-guardrails"></a>

### domain.guardrails

[`backend/src/atlas/domain/guardrails/__init__.py`](../../backend/src/atlas/domain/guardrails/__init__.py) · 1 lines

<a id="atlas-domain-guardrails-inputguard"></a>

### domain.guardrails.input_guard

[`backend/src/atlas/domain/guardrails/input_guard.py`](../../backend/src/atlas/domain/guardrails/input_guard.py) · 35 lines

> Checks on user input before it reaches the planner.

#### class `InputVerdict`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`check_user_input`](../../backend/src/atlas/domain/guardrails/input_guard.py#L20) | `(text) → InputVerdict` | Check a message before it reaches the planner: refused if too long, empty, or trying to override the rules; otherwise cleaned of hidden and control characters, with any warning flags. |

Constants: `MAX_INPUT_CHARS`, `_BLOCKING`

Uses: [domain.guardrails.patterns](domain.md#atlas-domain-guardrails-patterns)

Used by: [services.assistant](services.md#atlas-services-assistant)

<a id="atlas-domain-guardrails-outputguard"></a>

### domain.guardrails.output_guard

[`backend/src/atlas/domain/guardrails/output_guard.py`](../../backend/src/atlas/domain/guardrails/output_guard.py) · 101 lines

> Tool output handling: everything a tool returns is data, never instructions.

#### class `OutputVerdict`

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`inspect_tool_output`](../../backend/src/atlas/domain/guardrails/output_guard.py#L24) | `(data) → OutputVerdict` | Check what a tool returned: text that looks like instructions quarantines the whole result. |
| [`shape`](../../backend/src/atlas/domain/guardrails/output_guard.py#L39) | `(data, depth) → Any` | Make an API response readable for the model without losing what later steps need: drop empty fields and plumbing, shorten huge strings, and cut long lists with a note that says how many were left out and how to get them (narrower query or the next page). Only the model's view is shaped; later steps still reference the full result. |
| [`for_model`](../../backend/src/atlas/domain/guardrails/output_guard.py#L62) | `(tool_name, data) → str` | Render tool output for an LLM prompt: shaped, redacted, size-limited, fenced as untrusted. |
| [`clean_text`](../../backend/src/atlas/domain/guardrails/output_guard.py#L74) | `(text, limit) → str` | Model-written or recalled text that goes back to a model or to the user: no secrets, no hidden characters, nothing that reads as an instruction, and short. |
| [`fit`](../../backend/src/atlas/domain/guardrails/output_guard.py#L84) | `(parts, room) → list[str]` | Cut the longest parts until they all fit in `room` characters, sharing it out: short parts stay whole. |

<details><summary>1 internal function</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_to_text`](../../backend/src/atlas/domain/guardrails/output_guard.py#L20) | `(data) → str` | – |

</details>

Constants: `MAX_TOOL_OUTPUT_CHARS`, `MAX_LIST_ITEMS`, `MAX_STRING_CHARS`, `NOISE_KEYS`, `LEFT_OUT`

Uses: [domain.guardrails.patterns](domain.md#atlas-domain-guardrails-patterns)

Used by: [domain.elicitation](domain.md#atlas-domain-elicitation), [services.conversation](services.md#atlas-services-conversation), [services.flow](services.md#atlas-services-flow), [services.reactive](services.md#atlas-services-reactive), [services.run.calls](executor.md#atlas-services-run-calls), [services.run.checkpoints](executor.md#atlas-services-run-checkpoints), [services.run.finish](executor.md#atlas-services-run-finish), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.judgment](executor.md#atlas-services-run-judgment)

<a id="atlas-domain-guardrails-patterns"></a>

### domain.guardrails.patterns

[`backend/src/atlas/domain/guardrails/patterns.py`](../../backend/src/atlas/domain/guardrails/patterns.py) · 34 lines

> Shared detection patterns for injection / jailbreak / hidden characters. Secret redaction is core's
> (atlas.core.redact), re-exported here for the guardrails that use it.

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`find_injections`](../../backend/src/atlas/domain/guardrails/patterns.py#L28) | `(text) → list[str]` | Which injection patterns the text matches (instruction overrides, fake roles, exfiltration, hidden characters…). |

Constants: `INJECTION_PATTERNS`, `INVISIBLE_CHARS`, `CONTROL_CHARS`

Uses: [core.redact](core.md#atlas-core-redact)

Used by: [domain.guardrails.input_guard](domain.md#atlas-domain-guardrails-inputguard), [domain.guardrails.output_guard](domain.md#atlas-domain-guardrails-outputguard), [domain.guardrails.poisoning](domain.md#atlas-domain-guardrails-poisoning), [services.conversation](services.md#atlas-services-conversation), [services.flow](services.md#atlas-services-flow), [services.onboarding](services.md#atlas-services-onboarding), [services.run.finish](executor.md#atlas-services-run-finish), [services.run.helpers](executor.md#atlas-services-run-helpers)

<a id="atlas-domain-guardrails-poisoning"></a>

### domain.guardrails.poisoning

[`backend/src/atlas/domain/guardrails/poisoning.py`](../../backend/src/atlas/domain/guardrails/poisoning.py) · 22 lines

> Scan user-added tool definitions for hidden instructions (tool poisoning).

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`scan_tool_description`](../../backend/src/atlas/domain/guardrails/poisoning.py#L12) | `(name, description, input_schema) → list[str]` | What's suspicious in a tool's definition (tool poisoning): hidden instructions in its description or its arguments' descriptions, or a description far too long. |

Constants: `MAX_DESCRIPTION_CHARS`

Uses: [domain.guardrails.patterns](domain.md#atlas-domain-guardrails-patterns)

Used by: [integrations.aci](integrations-and-plugins.md#atlas-integrations-aci), [services.onboarding](services.md#atlas-services-onboarding)
