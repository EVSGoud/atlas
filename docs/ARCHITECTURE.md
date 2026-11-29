# Architecture

For a reviewer's walk-through of the whole system (database, every prompt and what goes into it, planning and execution logic, known gaps), see [SYSTEM_REVIEW.md](SYSTEM_REVIEW.md).

Atlas is an assistant that plans before it acts. It runs as one person's desktop app (the default) or as a multi-user server. Each user brings their own models, connects their own apps and tools, and gets requests planned as a DAG, executed with checks before and after every step, and rolled back when needed.

## Layers

```
api/        HTTP (FastAPI, versioned /v1 routers). Auth, validation, rate limits. No business logic:
            a route reads the request and calls one service.
services/   Use cases: assistant (chat/approve/answer/undo), planner, catalog, onboarding, servers (MCP
            servers, the registry, sign-in), mcp_auth, oauth, models (BYO LLM), connections, policies,
            chats, auth, desktop (single-user mode), setup, search (router + tool index).
            run/ is the executor, one file per part (engine, steps, calls, questions, approvals,
            checkpoints, judgment, finish, plus state, limits and helpers).
domain/     Pure logic, no I/O: models, policy engine, plan validator and data-flow checks, ${ref}
            resolution, session tool cache, saga journal, elicitation (a tool's questions), guardrails.
infra/      Adapters to the outside: database (SQLAlchemy + Alembic; repositories/ one file per area),
            tool adapters (native, HTTP, MCP remote and local programs), LLM providers, embedding
            providers, job queue.
core/       Settings, errors, logging, secret redaction, encryption. Imports nothing else from Atlas.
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

**Session cache.** Per session: pinned + warm (recently used, scored on recency/frequency/success with hysteresis) + fresh (router hits), within a fixed budget (`ATLAS_TOOL_BUDGET`, default 25). It decides which capabilities the planner sees, and is persisted in `sessions`.

## Planning and execution

- **Needs first:** before writing any step, the model lists `needs`: each result the user wants, in their words, and the menu tool that produces it, `judgment`, or `none`. A tool that only gets part of the way (a `mailto:` link for "email it") counts as `none`. This is the only place gaps come from, and a `none` is trusted even when a step looks related, because that step is usually the bent tool. An outcome given a tool that no step uses goes back to the model for a fix.
- **Scope expansion:** the planner starts from the session's small menu. For each `none` outcome, and each step naming a capability whose best tool isn't on the menu, the router searches the whole registry. The hits join the menu and the planner gets one more turn. A gap that survives either ends the run with an honest answer (the closest things Atlas can do, and any matching tools the user's policy turns off) or, when the rest can be done, becomes an approval that says what can't be done and asks whether to do the rest. A capability never binds to a nearest-but-unrelated tool.
- **What the run's reasoning may do.** The planner never sees tool output. Everything that does (judgment steps, the checkpoint, a replan, the answer) is held to more:
  - **What it writes counts as outside data.** A step a checkpoint rewrote, or one a patch or replan added, goes through the outbound check like data from an earlier step, and a write on this computer it changed asks first ("Atlas changed this step after reading earlier results"). A fixed-up read inside the one app that supplied the data stays exempt.
  - **A change to the plan uses the run's own tools plus the registry's best few for what's needed now** (a patch for one item stays with the run's own). New steps that make changes in an app the plan didn't touch, or do something riskier, wait behind an approval code adds; a read joins without one, and is asked about when it runs if it would carry data elsewhere. Tools a change brings in join the run's menu.
  - **One format for writing steps.** The rethink, and a reasoning step whose model can read 40,000+ characters, are shown the tools written the way the planner saw its menu (names, what, arguments, what each returns), so steps they write have the right arguments. When a decision says "replan" without writing the steps, they're written by the planner's own prompt with the run so far added to it, not by a prompt of its own: there's one planning prompt to tune.
  - **Changes to the plan take turns** (`run.plan_lock`): parallel steps that each want a change don't overwrite each other.
  - **Its input is fenced, redacted and fitted:** every piece of tool data goes through `for_model`, and the pieces share what the model can read (`prompt_chars`, from the model's context window). A prompt that would still overflow a local model is refused, not silently cut.
  - **Its reply is checked** (`infra/llm/outputs.py`): each role has a Pydantic model, each rethink action must bring what it needs (a retry its arguments, a pick its index, a plan edit 1–12 known operations), small slips are fixed, and a wrong reply gets one corrected try before the step falls back to something safe.
  - **Its questions are cleaned** before they reach the user, like any outside text.
  - **What's limited is going in circles, not trying.** It's told, and the decision doesn't run, when it repeats a decision, retries with arguments that just failed, or changes the plan back to a shape already tried. A step that has had 4 rethinks without anything it waits on getting done in between (warned on the 4th) is dropped with a note, and the rest of the run carries on; success in an unrelated branch doesn't buy it more tries. The model can also `stop` the run itself. Backstops: 5 rethinks per step, 8 changes to the plan, and the run's budget of model and tool calls (30 and 60, planning included). One model call is always kept for the final answer.
  - **The plain part of what it reads is fitted** (`_view` with a budget): fewer notes and tries, finished steps folded into a count, so it can't crowd out the data or push a small model's prompt past what it can read.
  - **Whether a value is real is the tool's to check** as it acts (the file exists, the customer is in the CRM), and its "can't, because…" comes back to the rethink. Atlas checks shape and declared formats before the call; sends, deletes and opens show the exact values to the user first.
- **The data flow is type-checked before the plan runs** (`domain/dataflow.py`). Each `${step.path}` is followed through the declared output of the step it points at: the field has to exist, `[0]` needs a list, and the value has to fit where it's used (allowing the coercions the call itself makes, such as a number into text). `foreach` must be a single reference to a list. Literal arguments get the call's own type check. Judgment steps declare typed results (`returns: ["path:string"]`). Tools imported from MCP or OpenAPI are trusted here, since their schemas are often incomplete, and checked when their result arrives.
- **Results are checked against what the tool declared:** in full (every type, at every depth) for built-in and registered tools, with empty values and extra fields allowed; top level only for imported ones. A mismatch goes to the checkpoint with the exact problem. A judgment's result is checked against its declared fields, with one corrected try.
- **A step that would change more than 3 things at once** (a `foreach` over files, say) shows every call first, with a yes or no for each.
- **"Allow for this chat" covers the tool and where it goes:** the arguments its contract names in `destination_args`, or else the usual recipient, address and path names. Allowing an email to Sam doesn't allow one to anyone else. A call with none of them is matched whole, so allowing it allows exactly that call again.
- **MCP servers get the same rules:** their address is checked at every call, and answers over 5 MB are refused.
- **HTTP tools are checked at every request and every redirect,** at the moment they're made, so an address that was public at registration can't be pointed somewhere private later. A credential never follows a redirect to another host, and answers over 5 MB are refused.
- **Large results are stored once** (`run_results`), by reference from the run's snapshot, instead of being rewritten and re-encrypted at every save.
- **Every run can be drawn as a graph** (`GET /v1/runs/{id}/flow`, `services/flow.py`, `js/views/flow.js`): its steps in the order they can run, each arrow labelled with the fields that pass along it, and for each step its exact arguments and result (from the audit trail, shaped and redacted), its items, timings and every decision made about it.
- **A failed run says so in plain words.** The internal reason stays in the run's notes and audit trail.
- **Done means the outcomes came true.** The plan's `needs` say what the user asked for; at the end each is met when a step of its tool finished. All met is Done, some is Partly done, none is Failed (unless the user chose to skip).
- **Never possible:** `out_of_scope` is for things no software should do (moving money, physical actions). Small models sometimes say it about ordinary things ("what time is it?"), so it still gets one look with a bigger menu; if that confirms it, the reply says "I can't do this", not "not yet".
- **Plan → bind → validate:** the plan is a graph of `tool` and `judgment` steps. `deps` lists what must finish first, and a step that uses `${other.field}` waits for `other` anyway, so independent steps run at the same time and a step after two others waits for both. Checks: cycles, references only to earlier steps, unknown tools, arguments against each tool's inputs, permissions, saga order (irreversible steps after reversible ones). One self-correction round. The model plans only the work: approvals and failures are the run's job, so the prompt doesn't coach it on either.
- **Execute** in parallel waves, with `foreach` fan-out into branches.
- **Preemptive checks:** all missing app connections are requested up front, before any work; arguments, policy and budget are checked before each call.
- **Approvals happen when a call is about to run,** from the tool's own registry entry: its risk (send and destructive ask, financial is refused), "always ask" tools (opening files and links), data carried to another app, or a call a crash may have interrupted. The exact call is shown. Calls that are ready together come as one approval with a yes or no for each. The plan never contains approval steps; the one exception is "I can't do X, do the rest?", which code adds, not the model.
- **Judgment steps decide.** A reasoning step gets a brief from the planner (what to decide, `criteria` for how to judge, `ask_if` for when only the user can) and the whole run (below). It returns `result` (data for later steps, the fields named in its `returns`) and `next`: continue, skip some later steps, replan the rest (with `edits` or `nodes` when it was shown the tools), ask the user, or `look_up` a missing fact with one of the run's read-only tools (at most twice) and decide again. It can't change its own step. An answer goes back to the same step, which reasons with it.
- **The reply** is what the run's code knows plus, usually, a model's words. A run that only did actions (not reads, where the result is the answer), with nothing skipped, declined, asked or reworked, gets "Done: <goal>" with no model call. Otherwise the answer call writes it; if that fails, the last results are shown as they came (cut, redacted) with all the notes. The answer is written warmly and briefly, reads results for what they mean ("already existed" means the request is met) and never names steps, tools or fields. What code adds is only what a model must not be trusted with: "Couldn't complete: <tool in plain words>." for a tool that never worked in the run (a call that failed and then worked isn't reported), "Not done" lines, and what was undone. The full record of every call stays in the run, the trace and the audit trail, not in the reply.
- **Model providers wait out rate limits:** a provider's `Retry-After` is believed (up to a minute a time, 6 tries); with no hint a rate limit waits 2, 4, 8, 16, 32 seconds; other errors are tried 3 times.
- **The whole run** (`executor._view`) is what every reasoning call works from: the request, the outcomes wanted, every step with its state, every result so far (fenced; the ones nearest the step first, so what's cut to fit matters least), every answer the user gave in this run, the notes, and what was already tried. Your answer to one step is seen by all later decisions and the reply.
- **The rethink.** Safe retries for transient errors come first, without a model. Anything else that's unclear goes to a model with the whole run in front of it: an error, an error inside a 200, the wrong shape, nothing where something was needed, or several candidates where the step takes the first (`${find.matches[0].path}` with three matches). It can retry with new arguments, pick a candidate, use another tool, edit any steps that haven't run (add, replace, remove, change arguments; the stuck step starts over as rewritten), write a whole new plan for the rest (in the decision itself, or written by the planner's own prompt), patch one item's work, skip, ask the user, or stop. Any change is checked like a new plan, keeps finished work, and its calls go through the same approvals. A decision that can't be carried out goes back to it with the reason.
- **A loop is rethought once per round, with nothing of it running.** `${item.field}` reads a field of the current element (`${item.root}` is the element itself, for plain values). What goes wrong for one item of a `foreach` step usually goes wrong for all, so a loop runs in rounds. An item that fails is kept, not decided on the spot (`_react` returns `RETHINK`); items that haven't started when it fails don't start (`_Held`, raised at their claim); in-flight items finish. When the round is over, the failures are decided one at a time (`_decide_loop`) with no call of the loop in flight, so nothing races the decision. A rewrite of the step (`edit_plan` with `set_args`/`replace` on that step only, allowed when code finds none of its items has worked and, for a reference that can't be filled in, that none still to run can fill it) sends every item not done through the new step with no model call of its own; otherwise the problem is one item's and is fixed for that item (`retry_with_args`, `patch_subtree`, `skip_with_note`). An item's own retry failing is decided in place (`run.deciding`). A loop step costs at most `MAX_LOOP_RETHINKS` decisions; items left after that are recorded as skipped with a note and a `loop_gave_up` event, never dropped silently. `replan` isn't offered to an item. Arguments a repair writes have their `${…}` filled in from the step's scope, and one that can't be is sent back, never to a tool as text.
- **Nothing is tied to one computer.** The laptop tools take paths relative to the allowed folder (the home folder unless `ATLAS_LAPTOP_ROOT` says otherwise) and are described to the model by name, never by full path, so a user name doesn't go to a hosted model in the tool descriptions. `Desktop`, `Documents`, `Downloads`, `Pictures`, `Music` and `Videos` mean this computer's own: where Windows keeps them (OneDrive moves two of them) or the Linux `user-dirs.dirs` file says, found when Atlas starts (`known_folders`) and checked by the same sandbox rules afterwards. A tool that raises is a failed call the rethink can read. Eval results are scrubbed of the home folder before they're written.
- **Edits and parallel steps never collide.** Everything runs on one thread, so what matters is where a step waits (for a slot, an app's write lock, a save, a backup, a model). A step is editable until its call begins. Its call begins at one moment (`Executor._claim`), after it has its turn: it checks that its definition is still the one its arguments came from and starts the call, with no wait between, so an edit can't land in the gap. The edit makes the same check just before the plan is swapped (`_apply`), also with no wait between: whichever of the two reaches its check first wins, and the other notices. If the step was edited it starts again from the plan as it is now (no model call); if it was removed it ends without calling; if it began first, the edit is refused. Steps a model writes for a replan are checked against the plan they were written for, and sent back if it changed meanwhile. `tests/unit/test_atomic_sections.py` fails if a wait is ever added inside either check-then-act stretch.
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

### Principles of planning and execution

These are the rules the planner, executor and rethink are built on. Each one is enforced in code or by a test, not by a prompt.

**Planning**
1. **The planner writes intent, code checks it.** A plan is data (steps, `deps`, references). Code validates it, binds tools, adds approval steps, and rejects what it can't run. The model never adds an approval itself.
2. **Plans are small and shaped.** At most 16 steps; steps that don't depend on each other run together; a step reads earlier results only through `${step.field}` / `${item.field}`, and a reference that can't be filled in is an error, never text sent to a tool.
3. **The plan is a living document, with one author at a time.** Every change takes `plan_lock` and bumps `plan_version`; a change written for an older plan is sent back.

**Execution**
4. **Waves and slots.** A wave starts every ready step; at most `max_parallel` calls run at once; writes to one app run one at a time.
5. **A step is editable until its call begins.** Its call begins at one moment (the claim), checked with nothing awaited between check and start. The same holds on the edit side.
6. **Stale means restart, not ask.** A step whose definition changed before it began starts again from the plan as it is; this costs no model call.
7. **Decide when nothing is running.** A loop's failures are decided only after its round has finished, one at a time. Nothing of the loop can race a decision, so no locks or turn-taking are needed.
8. **One decision for one cause.** Items that fail alike are decided once; a rewrite of the step is allowed only when code finds that none of its items has worked.
9. **Every limit ends in a visible note.** Per-step tries, stalls, decisions per loop, the model-call and tool-call budgets: what is left undone says so in the run's notes and trace; nothing is dropped silently.

**Safety**
10. **Policy runs on every call, at the moment of the call.** A swapped or rewritten call is a new call: it is checked, and approved by its exact tool and arguments (a fingerprint), not by the plan's earlier approval.
11. **An unknown outcome is asked about, never guessed.** If a call that can't safely be repeated timed out or crashed, nothing re-sends it without asking the user. It is recorded as under way before it starts, and a crash turns that record into a question.
12. **What tools return is data.** Output is screened and may be set aside before anything uses it (see Guardrails).

**Rethink**
13. **The model chooses, code limits.** It picks one of a fixed set of actions; code checks it can be carried out and sends it back with the reason if not. The same decision twice is refused.
14. **A rethink can only change what hasn't run.** It cannot recall a call already in flight or undo a finished one except through the journal.
15. **Progress, not attempts, is what's counted.** A step that tries again without anything upstream getting done is stalled and dropped; the rest of the run carries on.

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
| Next | desktop shell (Tauri) and installers; encrypting stored keys with the app-lock passphrase; Postgres full-text search instead of in-process BM25 at scale; streaming run updates (SSE) |
