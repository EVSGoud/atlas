# Atlas code reference

Every file, class and method in Atlas, with what it's for: 142 Python modules, 727 methods, 416 functions, 22 web app files. Generated from the code by [`docs/code-map/build.py`](../code-map/build.py), which also checks the hand-written parts against it.

For a clickable version, with search, an import map and journeys through the code, open [the code map](../code-map/index.html): see [its README](../code-map/README.md) for how.

## Layers

Each layer may use the ones below it, never the ones above.

| Layer | What it's for | Folders |
|---|---|---|
| **Web app** | Plain JavaScript screens over the /v1 API, no build step. Served by the backend at /app on the desktop, or on its own. | `frontend/public/js/views`, `frontend/public/js` |
| **Entry points** | Where requests come in: HTTP routes, the command line and the cloud worker. They read the request, call a service, and shape the answer. | `atlas/api`, `atlas/api/v1`, `atlas/cli.py`, `atlas/workers` |
| **Use cases** | What Atlas does: chat, planning, running a plan, tools, servers, sign-in, models, settings. Services hold the rules and call down into domain and infra. | `atlas/services`, `atlas/services/run`, `atlas/services/search`, `atlas/integrations`, `atlas/plugins` |
| **Rules** | Pure logic with no I/O: the shared data models, permission policy, plan checks, guardrails and how a tool's question is read. Easy to test on its own. | `atlas/domain`, `atlas/domain/guardrails` |
| **Outside world** | Everything that talks to something outside: the database, model providers, embeddings, the job queue, email and the tool adapters (MCP, HTTP, native). Also the local file library. | `atlas/infra/adapters`, `atlas/infra/db`, `atlas/infra/db/repositories`, `atlas/infra/llm`, `atlas/infra/embeddings`, `atlas/infra/queue`, `atlas/library` |
| **Foundation** | Settings, errors, logging, encryption and secret redaction. Imports nothing else from Atlas. | `atlas/core` |

## Pages

- [Entry points: API, command line, worker](entry-points.md): Where requests come in.
- [Use cases: services](services.md): What Atlas does. The executor has its own page.
- [The executor: services/run](executor.md): Running a plan, one file per part.
- [Rules: domain](domain.md): Pure logic with no I/O.
- [Outside world: infra](infra.md): Database, models, embeddings, queue and tool adapters.
- [The file library](library.md): Indexing and searching your files by what's in them.
- [Integrations and plugins](integrations-and-plugins.md): Outside catalogs and built-in tools.
- [Foundation and wiring: core, container](core.md): Settings, errors, logging, security, and how it's all wired.
- [The web app](frontend.md): one file per screen.
- [Tests](tests.md): what each test file covers.

## Journeys through the code

### You send a chat message

From the message box to the reply. The request is planned once, then carried out step by step; everything is saved as it goes, so a run survives a restart.

1. [`js/views/chat.js`](../../frontend/public/js/views/chat.js): Sends POST /v1/chat, then follows the run's live events.
2. [`api.v1.chat`](entry-points.md#atlas-api-v1-chat) `chat`: Checks the rate limit and hands the message to the assistant.
3. [`services.assistant`](services.md#atlas-services-assistant) `chat`: Checks the input (prompt injection, size), saves a run as queued and puts a start job on the queue. Answers at once with the run id.
4. [`domain.guardrails.input_guard`](domain.md#atlas-domain-guardrails-inputguard) `check_user_input`: Refuses instruction overrides; strips hidden and control characters.
5. [`infra.queue.jobs`](infra.md#atlas-infra-queue-jobs) `enqueue`: On the desktop the job runs as a task in the same process; in the cloud it goes through Redis to a worker.
6. [`services.assistant`](services.md#atlas-services-assistant) `_start`: Builds this person's context: their tools, rules, connections, servers, models and speed settings, and what the chat remembers.
7. [`services.preferences`](services.md#atlas-services-preferences) `get`: How many tools the planner sees, and the model budget for this request.
8. [`services.conversation`](services.md#atlas-services-conversation) `recall`: The last few turns word for word, older ones folded into a summary, all marked as untrusted.
9. [`services.search.router`](services.md#atlas-services-search-router) `search`: Finds the tools that fit the request (keywords plus meaning), leaving out ones the person's rules forbid.
10. [`services.planner`](services.md#atlas-services-planner) `plan`: The model writes a plan; Atlas binds each step to a real tool and checks it (arguments, data flow). One round of self-correction if something doesn't fit.
11. [`services.run.engine`](executor.md#atlas-services-run-engine) `advance`: Runs the plan in waves: every step whose inputs are ready runs together.
12. [`services.run.steps`](executor.md#atlas-services-run-steps) `_step`: A tool call, or a judgment step the model does itself.
13. [`services.run.calls`](executor.md#atlas-services-run-calls) `_invoke`: Checks the rules, asks for approval if needed, then calls the tool with a time limit and retries.
14. [`infra.adapters.mcp`](infra.md#atlas-infra-adapters-mcp) `call`: Talks to the tool (MCP here; http.py and native.py for the others). What comes back is treated as data, never instructions.
15. [`services.run.checkpoints`](executor.md#atlas-services-run-checkpoints) `_checkpoint`: Checks the result; repairs a failed call, or rethinks the rest of the plan.
16. [`services.run.finish`](executor.md#atlas-services-run-finish) `_finish`: Writes the reply and the summary, and saves the run as done.
17. [`api.v1.chat`](entry-points.md#atlas-api-v1-chat) `run_events`: Each save wakes the live stream (core/changes.py), and the chat screen updates.

### A step needs your yes

A step that would change something (send, delete, pay) pauses the run. Nothing waits in memory: the pause is saved, so you can answer hours later.

1. [`services.run.calls`](executor.md#atlas-services-run-calls) `_invoke`: Before calling, the policy says ask: by your rules, or because data would leave for somewhere new.
2. [`domain.policy`](domain.md#atlas-domain-policy): Layered rules (organisation, then yours, then grants you've given) decide allow, ask or deny.
3. [`services.run.approvals`](executor.md#atlas-services-run-approvals) `_pause_for_approval`: Builds what you'll see: the exact call, what it changes, and a preview of data going out.
4. [`services.run.engine`](executor.md#atlas-services-run-engine) `advance`: Catches the pause, marks the run waiting and saves it with the pending question.
5. [`js/views/chat.js`](../../frontend/public/js/views/chat.js): Shows the approval card with Approve and Reject (for loops, per item).
6. [`api.v1.chat`](entry-points.md#atlas-api-v1-chat) `approve`: POST /v1/runs/{id}/approve; the assistant queues an approve job.
7. [`services.assistant`](services.md#atlas-services-assistant) `_resume`: Loads the saved run and hands your answer to the executor.
8. [`services.run.approvals`](executor.md#atlas-services-run-approvals) `approve`: Rejected steps are skipped; approved ones run, then the run carries on from where it stopped.
9. [`services.run.calls`](executor.md#atlas-services-run-calls) `_compensate`: If you stop or undo later, calls that can be undone are undone, newest first.

### A tool asks you a question

An MCP server can stop mid-call and ask ("How many people?"). Atlas waits briefly for a live answer, otherwise pauses with the question saved.

1. [`infra.adapters.mcp`](infra.md#atlas-infra-adapters-mcp) `asking`: The MCP SDK hands Atlas the server's question.
2. [`domain.elicitation`](domain.md#atlas-domain-elicitation) `read_request`: Reads and checks it: cleaned words, small flat forms only, https links only, never passwords, keys or card numbers.
3. [`services.run.questions`](executor.md#atlas-services-run-questions) `_asker`: Gives a saved answer if this question was answered before; otherwise puts it to you.
4. [`services.run.questions`](executor.md#atlas-services-run-questions) `_wait_live`: Marks the run waiting and holds the call open for up to two minutes.
5. [`services.assistant`](services.md#atlas-services-assistant) `command`: Your answer is checked against the form. If the call is still open it goes straight back (LiveQuestions).
6. [`services.run.calls`](executor.md#atlas-services-run-calls) `_invoke`: No answer in time: the tool hears cancelled and the run pauses with the question saved.
7. [`services.run.questions`](executor.md#atlas-services-run-questions) `answer`: A later answer is stored; the step runs again and gets it the moment the tool asks the same question.

### You add an MCP server

By address, as a program on this computer, or from the official MCP Registry. Its tools are usable as soon as they're read; better descriptions are written afterwards.

1. [`js/views/servers.js`](../../frontend/public/js/views/servers.js): The Servers screen: search the registry, fill in what it needs, approve a command. A server that needs sign-in asks straight away.
2. [`api.v1.tools`](entry-points.md#atlas-api-v1-tools) `add_from_registry`: Reads the request and hands it to the servers service.
3. [`services.servers`](services.md#atlas-services-servers) `add_from_registry`: Builds the command from the registry's own entry (never from the caller), and shows it to you for a yes first.
4. [`integrations.mcp_registry`](integrations-and-plugins.md#atlas-integrations-mcpregistry) `build_command`: npx, uvx or docker, with pinned versions and the inputs you gave.
5. [`services.servers`](services.md#atlas-services-servers) `add`: Only the computer's owner, in the desktop app, can add a program. Saves the server and queues reading its tools.
6. [`services.onboarding`](services.md#atlas-services-onboarding) `index_mcp_server`: Lists the server's tools, scans them for hidden instructions, sets each one's risk and stores them in one short write. Nothing is held open while a model works.
7. [`services.onboarding`](services.md#atlas-services-onboarding) `enrich_later`: In the background, a model writes better descriptions one tool at a time; a rate-limited model stops it until the next refresh.
8. [`infra.adapters.mcp_local`](infra.md#atlas-infra-adapters-mcplocal): A program server is started once and kept running, with only the environment it was given.
9. [`services.servers`](services.md#atlas-services-servers) `sign_in`: A server that needs sign-in: Atlas discovers its sign-in service, registers itself and shows you which site you'll sign in at.
10. [`services.mcp_auth`](services.md#atlas-services-mcpauth) `discover`: The MCP authorization spec: protected-resource metadata, then the sign-in server's metadata, then dynamic registration.
11. [`api.v1.vault`](entry-points.md#atlas-api-v1-vault) `oauth_callback`: After sign-in the tokens are saved encrypted, and the server's tools are read again.

### You ask for a Notion task before signing in

Servers like Notion's show no tools until you sign in, so nothing could plan with them. A request that names one waits for the sign-in, then carries on by itself.

1. [`services.assistant`](services.md#atlas-services-assistant) `_unsigned_servers`: The request names a server that's still waiting for sign-in ("…in my Notion…").
2. [`services.assistant`](services.md#atlas-services-assistant) `_wait_for_sign_in`: The run waits with a Sign in button, before any planning: there are no tools to plan with yet.
3. [`js/views/chat.js`](../../frontend/public/js/views/chat.js): Shows the button; pressing it shows which site you'll sign in at, then opens it.
4. [`api.v1.vault`](entry-points.md#atlas-api-v1-vault) `oauth_callback`: The sign-in comes back: the token is saved and the server's tools are read again.
5. [`services.assistant`](services.md#atlas-services-assistant) `_signed_in`: The chat says "Signed in to notion ✓, reading its tools" at once.
6. [`services.assistant`](services.md#atlas-services-assistant) `_after_tools_read`: Once the tools are read, every request waiting for this server is planned.
7. [`services.assistant`](services.md#atlas-services-assistant) `_plan_again`: Plans it only when every server it waits for has its tools; then it runs like any other request.

### Atlas starts up

What happens when you run atlas serve.

1. [`cli`](entry-points.md#atlas-cli): Reads settings and starts the web server.
2. [`core.config`](core.md#atlas-core-config): Settings come from ATLAS_ environment variables or a .env file.
3. [`container`](core.md#atlas-container) `Container`: Builds every service once and wires them together; loads plugins (laptop, library).
4. [`api.app`](entry-points.md#atlas-api-app) `create_app`: Builds the FastAPI app, its routes, security headers and the web app at /app.
5. [`container`](core.md#atlas-container) `startup`: Encrypts any old plain rows, syncs built-in tools into the catalog, sets up the desktop owner.
6. [`services.assistant`](services.md#atlas-services-assistant) `keep_sweeping`: Every minute: picks up runs whose worker died, and expires pauses nobody answered.

## Rules the code keeps

- **Imports go down the layers.** Routes call services; services call domain and infra; nothing calls up. The Layers view counts every import in the code and shows any that break this.
- **Routes stay thin.** A route reads the request, checks the scope (scoped("tools:write")) and calls one service. It doesn't open repositories or hold rules. The rules for adding a server, for example, are in services/servers.py, not in api/v1/tools.py.
- **Every query is per person.** Repositories for someone's data are created with their user id, and every query filters on it. A route never takes a user id from the request: it comes from the signed-in token.
- **Wiring lives in one place.** container.py builds each service once and passes it what it needs. Services don't import the container: the assistant declares what it uses as a Protocol (AssistantDeps), and the others take their parts in the constructor.
- **Runs survive anything.** A run is saved as it goes, and a call with side effects is recorded before it starts, so a crash never repeats it. Pauses (approval, sign-in, a tool's question) are saved too, and resume in any process.
- **Never wait on a model with the database open.** Read what's needed, close the session, let the model work, then write in one short session. A slow or rate-limited model must never lock other requests out.
- **Tool output is data.** Whatever a tool returns is cleaned, size-limited and fenced as untrusted before a model sees it. Text that looks like instructions is quarantined. The model never writes free-form actions: every answer is checked JSON.
- **The executor is one class in parts.** services/run/engine.py defines Executor, built from mixins (one file each). Mixin methods declare self: Executor, so mypy still checks every body; only mypy's mixin self-type rule is switched off in those files. Old imports from services/executor.py still work.
- **Errors have codes.** Raise BadRequest, Forbidden, NotFound or Conflict (core/errors.py) with words a person can act on. The API turns them into HTTP answers.
- **Checks before you're done.** 
   - pytest: unit and integration tests
   - ruff check src tests
   - mypy src
   - python docs/code-map/build.py, so these docs match the code
   - Integration tests run the real app against fakes: a scripted model, real MCP servers in-process and over stdio.
