# Roadmap: from assistant to harness

The goal: a harness any organisation can run in its own cloud, with its own models, tools and agents, onboarded through one set of rules.

Decisions so far:

- **The registry is the standard.** A tool is a registry entry that passes the onboarding rules. How it connects (HTTP endpoint, MCP, native) is a detail of its binding.
- **Direct endpoints are the main path.** MCP is an import option for tools that already speak it.
- **Agents are tools.** Same entry, same rules, same call path. Slow calls and questions back are general tool features, and an agent's risk is the worst thing it can do.
- **One deployment per organisation.** The deployment is the organisation, so there's no tenant column. One codebase, one versioned install; organisations differ only by config.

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

## 3. Slow tools and agents

- [ ] Start a call and check back, or take a callback
- [ ] `needs_input` status that becomes a normal question pause
- [ ] Limits on delegation depth, and a budget shared with the parent run
- [ ] Replan when a failure breaks the plan, at most twice per run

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

- [ ] "Allow for this chat" is per tool; narrow it to tool and destination
- [ ] Get GitHub CI to run: the workflow has never started
- [ ] Try the approval dialogs in a browser with a real model
- [ ] Test with a real Ollama model and the Docker deployment, including crash recovery with real arq workers
- [ ] Re-check MCP servers on a schedule, not only on refresh
- [ ] HTTP tools: re-check the address at call time and after redirects, not only at registration
- [ ] Save each step as its own record if run snapshots get too big to rewrite
