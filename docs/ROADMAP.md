# Roadmap: from assistant to harness

The goal: a harness any organisation can run in its own cloud, with its own models, tools and agents, onboarded through one set of rules.

Decisions so far:

- **The registry is the standard.** A tool is a registry entry that passes the onboarding rules. How it connects (HTTP endpoint, MCP, native) is a detail of its binding.
- **Direct endpoints and MCP are both first-class.** A tool is a registry entry either way; MCP servers can be remote, a program on this computer, or picked from the official MCP Registry.
- **Agents are tools.** Same entry, same rules, same call path. Slow calls and questions back are general tool features, and an agent's risk is the worst thing it can do.
- **One deployment per organisation.** The deployment is the organisation, so there's no tenant column. One codebase, one versioned install; organisations differ only by config.

## Where it stands

Atlas works as a desktop app: chat, planning, running plans with approvals and undo, the file library, laptop
tools, about 1,000 imported REST tools, and any MCP server (remote, local program, or from the registry, with
sign-in and tools' questions). About 650 automated tests pass, with ruff and mypy clean. The tests run the real app
against fakes: a scripted model, fake APIs, and real MCP servers in-process and over stdio.

What that doesn't prove yet, and how to close each gap:

| Gap | Why it matters | How to work on it |
|---|---|---|
| **Sign-in with a real MCP server** | Discovery is checked live against Notion, Linear, Sentry and Atlassian, but no one has completed a sign-in end to end | Add Notion's server, press Sign in, finish in the browser, run a chat that uses one of its tools. Then do the same for Linear |
| **A full run with a real model in the browser** | Approvals, questions and sign-in pauses are tested through the API, not by a person clicking | One session per pause type with a hosted model, noting anything confusing. Turn each problem into a test |
| **Speed on free model tiers** | Atlas's own work is under 5 s, but Groq's free tier (about 8,000 tokens a minute per model) adds waits of 20–90 s | Use a second small model for judgment steps and replies; send the reasoning steps a shorter tools block; show "waiting for the model's rate limit" in the chat; load the search model at startup |
| **CI has never run** | Nothing checks a push or pull request | The workflow (`.github/workflows/ci.yml`) runs on pushes to `main` and on pull requests: open a pull request from this branch and fix whatever fails on Linux and Postgres |
| **Local MCP programs aren't sandboxed** | An approved program runs with your rights on your computer | Offer Docker as the default way to run registry packages (`docker run -i --rm`, no host mounts unless asked), and warn more strongly for `npx`/`uvx` |
| **Ollama, Docker deployment and cloud workers** | Tested with fakes; never run together on real infrastructure | `make up-llm`, then `deploy/smoke.py`, then kill a worker mid-run and check the run carries on |
| **Cloud mode and tools' questions** | With workers, a question pauses the run at once instead of waiting for a live answer | Carry answers to the worker through Redis pub/sub (the same need as live updates across replicas, section 5) |
| **Atlas as an MCP server** | Other MCP clients can't use Atlas's planning and approvals yet | Expose chat, run status and approvals as MCP tools over stdio and Streamable HTTP, with the same per-person auth |
| **One stale live test** | `tests/integration/test_aci_live.py` expects one exact plan for a Hacker News request from a live model | Check what the run did (the right tools were called, an answer came back) instead of the exact steps |
| **Installing it** | It needs Python and a terminal | A packaged desktop build (PyInstaller or Briefcase) with the web app inside and an installer per OS |

## MCP

- [x] Remote servers by address (Streamable HTTP), tools read and onboarded like any other
- [x] Sign-in per the MCP authorization spec: discovery, dynamic registration, PKCE, the `resource` parameter, token refresh and revocation, asking again for more access
- [x] A client id of your own for services that don't allow registration (GitHub)
- [x] Programs on this computer (stdio): shown and approved first, owner only, own environment, restarted after a crash, a log per server
- [x] The official MCP Registry: search, setup forms, commands built from the entry
- [x] Tools' questions (elicitation): forms and links, live answer or a saved pause, never secrets
- [ ] Docker sandboxing for local programs
- [ ] Re-read a server's tools when it says they changed (`notifications/tools/list_changed`)
- [ ] Atlas as an MCP server
- [ ] MCP resources and prompts (only tools are used today)

## 1. Harness reliability

Durable runs
- [x] Save a run as it goes, not only at pauses and the end
- [x] Record a call with side effects before making it, so a crash can't hide it
- [x] Heartbeat on running jobs, so a dead worker can be told from a slow one
- [x] Find abandoned runs on startup and every minute, and continue them
- [x] After a crash: finished steps stay finished, reads run again, and a call that may have happened asks you
- [x] A re-delivered queue job can't restart a run

Pauses and limits
- [x] Paused runs expire (approval 24 hours, question or sign-in 7 days)
- [x] Time budget counts total working time, not per resume
- [x] At most 5 calls at once per run, and one write at a time per app
- [x] A patch can't be patched, and has a size limit

Answers and failure handling
- [x] A real final answer written from the results
- [x] Answering a question moves on instead of asking again
- [x] Steps that need a skipped step are skipped cleanly
- [x] Undo offered after failed and expired runs, not only finished ones
- [x] A broken `${ref}` goes to repair instead of failing the run
- [x] A 200 response that reports an error counts as a failure
- [x] A timed-out call with side effects is never repeated automatically
- [x] The planner sees each capability's arguments and output fields

## 2. Tool contract

- [x] One written contract: risk, input and output shapes, retry safety, undo, timeout
- [x] Register a single endpoint directly, with no OpenAPI spec
- [x] Import MCP `outputSchema` and annotations, and OpenAPI response schemas
- [x] A tool can declare itself riskier than Atlas's guess; only an admin can lower it
- [x] A re-registered or refreshed tool goes back through the rules, and a real change drops its standing grants
- [x] Onboarding report: what passed, what was refused, and why
- [x] Screens: a registry view, and adding a tool with a live preview

## Conversations and records

- [x] Chats stored, listed and shown again; new chat, delete chat
- [x] Follow-up messages: the planner gets a rolling summary and the last 6 turns
- [x] Recalled text is cleaned and fenced, and values from history go through the outbound check
- [x] Audit trail: messages, guard verdicts, plans, tool calls, approvals, replies; an Audit log screen
- [x] Refused messages are kept
- [x] Chats, run data, memories and audit details encrypted in the database

## Harness hardening

- [x] What a model writes after reading tool output counts as outside data (outbound check; local writes it changed ask)
- [x] Replans and patches use only the run's menu; a new app or more risk asks first
- [x] Every reasoning prompt gets tool data fenced, redacted and fitted to the model's context window
- [x] A local prompt that would overflow is refused, not silently cut
- [x] Pydantic checks on every model reply, one corrected try, then a safe fallback
- [x] Questions built from tool output are cleaned before the user sees them
- [x] No circles: the same decision twice or an empty retry stops; one model call kept for the answer
- [x] Outcome check at the end: Done, Partly done or Failed per outcome
- [x] Ranked results: a clear first match needs no checkpoint
- [x] Store large tool results by reference (models already get compact, fitted views)
- [x] Eval of whole runs (`evals/runs`): a scripted world with failures, real models making the decisions
- [x] Type-check the plan's data flow before it runs; `foreach` must be a reference to a list
- [x] Check results in full against declared outputs; judgment results against their declared fields
- [x] A step changing more than 3 things at once shows them all first
- [x] A failed run answers in plain words
- [x] Flow view: each run as a graph, with what passed between steps and each step's arguments and result
- [x] Tool contract can name its destination arguments; otherwise "Allow for this chat" covers only the exact call
- [x] MCP calls: address checked at every call, answers capped at 5 MB

## 3. Slow tools and agents

- [ ] Start a call and check back, or take a callback
- [ ] `needs_input` status that becomes a normal question pause
- [ ] Limits on delegation depth, and a budget shared with the parent run
- [x] Replan when a failure breaks the plan, at most twice per run
- [x] Judgment steps that decide what happens next (continue, skip, replan, ask)
- [x] Approvals only when a call is about to run, batched; never planned
- [x] Several candidates where one is taken: the checkpoint picks one or asks, and answers feed back in

## 4. Models and plugins

- [ ] Provider registry in place of the hardcoded provider lists
- [ ] Plugin manifest (`atlas-plugin.yaml`) with name, version, tools and credentials
- [ ] Narrow plugin API in place of the whole `Container`
- [ ] Per-organisation model allowlist and cost limits

## 5. Organisation deployment

- [x] Shared organisation tools (HTTP tools, by admins)
- [ ] Shared organisation models and MCP servers
- [ ] SSO (OIDC first, then SAML)
- [ ] Audit: retention rules, tamper evidence, and recording prompts sent to models
- [ ] Key rotation for encrypted data, and encrypting `library.db`
- [ ] Metrics and tracing (OpenTelemetry), webhooks
- [ ] Encryption keys from a secrets manager
- [ ] Install package (Helm chart or Terraform), with upgrades and migrations
- [ ] Database connection pooling and Redis pub/sub for live updates
- [ ] Per-tool and per-model rate limits
- [ ] Load test, to replace guesses with capacity numbers
- [ ] Stable versioned API, SDK and developer docs

## Also open

- [x] "Allow for this chat" covers the tool and its destination
- [x] Code layout: thin routes, one service per area, the executor and the repositories split one file per part, no import going up a layer
- [ ] Get GitHub CI to run: the workflow has never started (see Where it stands)
- [ ] Try the approval dialogs in a browser with a real model (see Where it stands)
- [ ] Test with a real Ollama model and the Docker deployment, including crash recovery with real arq workers
- [ ] Re-check MCP servers on a schedule, not only on refresh
- [x] HTTP tools: re-check the address at every request and redirect; answers capped at 5 MB
- [ ] Save each step as its own record if run snapshots get too big to rewrite
