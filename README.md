# Atlas

**An open-source AI assistant that runs on your computer and plans before it acts.** Ask it to do something
("find the lease and tell me the deposit", "move last month's screenshots into a folder", "email Sam the
invoice"). Atlas turns the request into a plan, checks each step before running it, asks before anything
destructive, and can undo what it changed.

- **Private by default.** The app, your chats, your API keys (encrypted) and the index of your files stay on
  your computer. With a local model (Ollama, LM Studio) nothing leaves it at all.
- **Searches your files by what's in them:** photos by what they show, scans and receipts by their text,
  documents, slides, spreadsheets, audio and video. Indexing runs in the background, in batches you can pause.
- **Uses your computer and your apps:** files, folders, apps and the clipboard on your laptop, plus about 1,000
  tools across 95 apps (GitHub, Gmail, Slack, Stripe, Notion…) with your own keys or sign-ins, and any
  MCP server or OpenAPI spec you add.
- **Any model:** local (Ollama, LM Studio, llama.cpp, vLLM) or hosted (Anthropic, OpenAI, Gemini, OpenRouter,
  Groq, Mistral…).

Apache-2.0. Read [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for how it works.

## Get started

Needs Python 3.11+. For a fully local setup, also install [Ollama](https://ollama.com/download).

```bash
git clone https://github.com/EVSGoud/atlas.git && cd atlas
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e "backend[library]"                       # without [library]: everything except file search
cd backend && atlas serve --open
```

Your browser opens Atlas, and a short setup asks for two things:
1. **A model.** It finds one already running on your computer, or downloads a good open model for Ollama
   (`qwen2.5:7b`, 4.7 GB). You can also paste an API key.
2. **Folders to search.** It suggests Documents, Pictures and Downloads and estimates how long indexing takes.

There's no account to create. Atlas is one person's app. To open it again later, run `atlas open`.
To require a passphrase, turn on **App lock** under Account.

Your data lives in `~/.atlas`, and its encryption keys are in your OS keychain. `atlas backup` saves
everything to a zip (`--with-keys` to restore it on another computer) and `atlas restore` brings it back.
Delete the folder to start over.

Before Atlas sends anything it read (a file, an email, a web page) to an online service, it shows you the
exact request and asks. Text can carry instructions you never wrote.

## Repository

```
backend/     the Python app: API, planner and executor, tools, the file library (src/atlas), tests, examples
frontend/    the web app: plain HTML, CSS and JavaScript modules (no build step), plus its nginx image
deploy/      self-hosting the multi-user server: env template, secret generator, smoke test, model-server overlay
docs/        architecture
```

| Command | What it does |
|---|---|
| `make serve` | the desktop app (opens your browser) |
| `make check` | ruff + mypy + tests |
| `make demo` | an offline, narrated walkthrough (scripted model, mock apps) |
| `make dist` | a wheel with the web app inside |
| `make up` | the self-hosted multi-user server in Docker (below) |

Python commands run from `backend/`. Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) and,
for vulnerabilities, [SECURITY.md](SECURITY.md).

## Two ways to run it

| | Desktop app (default) | Self-hosted server |
|---|---|---|
| For | one person, on their own computer | a team or family, on a server you run |
| Sign-in | none (opened by the app; optional passphrase) | accounts with email confirmation, sessions, password reset |
| Data | SQLite in `~/.atlas` | Postgres + pgvector, Redis workers |
| Laptop tools and file library | yes | no (the server can't see anyone's computer) |
| Start it | `atlas serve --open` | `docker compose up` (below) |

`ATLAS_MODE=local` (default) or `cloud` picks one. Local mode can also have accounts: set `ATLAS_SINGLE_USER=false`.

## Self-hosting the multi-user server

`docker-compose.yml` runs the same services production uses, on localhost:

| Service | Locally | In production |
|---|---|---|
| Database | `pgvector/pgvector:pg16` | managed Postgres 16 with pgvector (RDS, Cloud SQL, Neon, Supabase) |
| Queue + shared rate limits | `redis:7` | managed Redis (ElastiCache, Memorystore, Upstash) |
| Email | Mailpit (inbox at http://localhost:8025) | any SMTP provider (SES, Postmark, SendGrid) |
| Release step | `migrate` container (`atlas migrate`) | the same, once per deploy |
| Web app | `web`: nginx serving `frontend/` (http://localhost:3000) | the same image on any container host, or the files on a CDN with `/v1` rewritten to the API |
| App | `api` (direct at http://localhost:8080/docs) and `worker` | the same image; scale each independently |
| Default model (optional) | Ollama on your GPU (`deploy/compose.llm.yml`) | vLLM / TGI on GPU servers, or a hosted API under your key |

```bash
python deploy/make_env.py                  # deploy/cloud.env with fresh secrets (git-ignored)
docker compose up -d --build --wait         # or `make up-llm` to add the self-hosted model
docker compose run --rm -e ATLAS_ADMIN_PASSWORD='…' api atlas create-admin you@example.com
python deploy/smoke.py                     # web app + proxy, sign-up email, verify, cookie sign-in, a run, reset, sign-out
```

For production, point `ATLAS_DATABASE_URL`, `ATLAS_REDIS_URL` and the `ATLAS_SMTP_*` settings at the managed services, set `ATLAS_PUBLIC_BASE_URL` and `ATLAS_WEB_URL` to the web app's `https://` address (that turns on Secure cookies and HSTS), and set `ATLAS_FORWARDED_ALLOW_IPS` to your load balancer. `/healthz` is liveness and `/readyz` checks the database and Redis. To run Atlas from the venv against these services, start only `postgres redis mailpit`; `make test-services` runs the test suite against them.

### Which model runs in the cloud

The server calls models over HTTPS, so every model it uses has to be reachable from the server:

1. **The user's own key** (Anthropic, OpenAI, OpenRouter, Groq…): set up per user in the web app and stored encrypted. This is the default path.
2. **A platform default** (`ATLAS_DEFAULT_LLM_*`) for users without a key. It can be a hosted API billed to you, or an open model on GPU servers you run (vLLM, TGI or Ollama; all speak the OpenAI API). Operator-set URLs may be private addresses.
3. **A model on the user's own computer** (Ollama, LM Studio) can't be reached from the cloud. In cloud mode, user-supplied URLs pointing at localhost or private networks are refused so nobody can make the server probe its own network. Using a laptop model needs the desktop companion, which isn't built yet: the laptop would call its own model and the cloud would keep the account and runs.

## API (v1)

| Area | Endpoints |
|---|---|
| Desktop | `GET /v1/auth/desktop` · `POST /v1/auth/desktop/open` (launch token or passphrase) · `PUT /v1/auth/desktop/lock` |
| Setup | `GET /v1/setup` · `POST /v1/setup/complete` |
| Library | `GET /v1/library` · `/suggestions` · `/browse` · `/failures` · `POST /estimate` · `POST/PATCH/DELETE /folders` · `PUT /preferences` · `POST /scan` · `/pause` · `/resume` · `/cancel` |
| Auth (accounts) | `POST /v1/auth/register` · `verify-email` · `verify-email/resend` · `login` · `refresh` · `logout` · `logout-all` · `password` · `password/forgot` · `password/reset` · `GET /v1/auth/me` · `GET/DELETE /v1/auth/sessions` · `GET/POST/DELETE /v1/auth/devices` |
| Models | `GET/POST /v1/models` · `POST /v1/models/{id}/test` · `DELETE /v1/models/{id}` |
| Connections | `GET /v1/connections` · `PUT/DELETE /v1/connections/{auth_ref}` |
| Tools | `GET /v1/tools` · `GET /v1/tools/search?q=` · `PATCH /v1/tools/{id}` · `GET/POST /v1/tools/servers` · `POST /v1/tools/servers/{id}/refresh` · `POST /v1/tools/openapi` |
| Policies | `GET/POST /v1/policies` · `DELETE /v1/policies/{id}` · `GET /v1/policies/audit` |
| Chat & runs | `POST /v1/chat` · `GET /v1/runs` · `GET /v1/runs/{id}` · `/trace` · `POST /approve` · `/answer` · `/undo` |

Runs execute in the background: `POST /v1/chat` returns at once with a run id; poll `GET /v1/runs/{id}`. Add `?wait=true` to block until the run pauses or finishes.

## Backend layout

```
backend/src/atlas/
  api/            FastAPI app, deps, /v1 routers
  core/           settings, security (encryption, URL checks), errors, logging
  domain/         pure logic: models, policy, validator, refs, session cache, journal, guardrails
  services/       assistant, planner, executor, reactive, catalog, onboarding, models, connections,
                  policies, auth, desktop (single-user mode), search/ (router, multi-view tool index, BM25)
  infra/          db/ (ORM, repositories, Alembic migrations), adapters/ (native, http, mcp),
                  llm/ (providers, prompts), embeddings/, queue/
  workers/        arq worker
  container.py    composition root
  library/        the file library: extraction, models, store, search, folders + background indexing job
  plugins/        built-in tools: laptop, library
  cli.py          atlas serve [--open] | open | migrate | worker | create-admin | library | catalog
backend/examples/flight_delay/   demo plugin (mock apps, scripted LLM) + narrated run
backend/tests/unit · tests/integration   (integration runs on SQLite, and on Postgres when ATLAS_TEST_PG_URL is set)
```

## Extending with your own built-in tools

Write a plugin module and list it in `ATLAS_PLUGINS`:

```python
def register(container):
    @container.natives.tool("weather", "forecast", "Get the forecast for a city.",
                            capabilities=["weather forecast"], example_queries=["will it rain tomorrow"])
    async def forecast(city: str): ...
```

Users add tools at runtime through the API: one endpoint at a time ([tool contract](docs/TOOL_CONTRACT.md)), or by importing an MCP server or OpenAPI spec. Those tools stay private to the user who added them, unless an admin registers one for everyone.

### Importing a large integration catalog

```bash
git clone --depth 1 https://github.com/aipotheosis-labs/aci ../aci       # Apache 2.0
atlas catalog import-aci ../aci/backend/apps                            # or --apps github,gmail,slack
```

This imports ACI.dev's REST integrations (about 970 tools across 98 apps) into the shared catalog. Atlas calls each vendor's API directly; users connect their own account or API key per app.

```bash
atlas catalog benchmark --embedder local     # where the right tool ranks for 60 realistic requests
atlas catalog enrich                         # LLM-written descriptions + example requests (needs ATLAS_DEFAULT_LLM_*)
```

### Your vault: signing in and API keys

When a step needs an app you haven't connected, the run pauses with a link: **Sign in to Gmail** (OAuth with PKCE), or **Add your API key** (a small form). After you finish, the run resumes by itself. OAuth tokens renew silently before they expire. If an API rejects a credential, Atlas tries one silent refresh, and otherwise asks you to reconnect, then continues from that step.

- `GET /v1/vault` lists your credentials: kind, status (active, expiring, expired, invalid), expiry, last used, and a masked hint.
- `PUT /v1/vault/{app}` adds or replaces a key, with an optional label and expiry. `DELETE /v1/vault/{app}` removes it.
- OAuth endpoints for imported apps come from the catalog. An admin adds each provider's client once: `PUT /v1/vault/providers/{app}` or `ATLAS_OAUTH_CLIENTS`. The redirect URL to register with the provider is `ATLAS_PUBLIC_BASE_URL/v1/oauth/callback`.
- `ATLAS_CONNECT_MODE=upfront` asks for every app before a run starts, instead of at the step.

### Bringing your model

`GET /v1/models/presets` lists every supported way:
- **hosted APIs:** Anthropic, OpenAI, Gemini, Groq, Mistral, DeepSeek, Together, Fireworks, xAI
- **clouds:** Azure OpenAI, Amazon Bedrock, Vertex via LiteLLM
- **gateways:** OpenRouter (including "sign in with OpenRouter"), LiteLLM
- **local servers:** Ollama, LM Studio, llama.cpp, vLLM, Jan

`POST /v1/models/discover` finds local servers that are running. `/available` lists a provider's models for your key, and `/quick` creates and tests your profiles in one call.

- **Adapters:**
  - `anthropic` (with prompt caching), `openai`, `openai_compatible`,
  - native `ollama` (JSON-schema output) and native `gemini`,
  - `vertex`, which signs in with a service-account JSON key and renews the token itself.
- **Ollama models:** `GET /v1/models/ollama` lists installed models (size, quantization, which are loaded). `POST /v1/models/ollama/pull {"model": "llama3.1:8b"}` downloads one, and `DELETE /v1/models/ollama/{name}` removes it. A `base_url` reaches Ollama on another machine.
- **Setup probe:** if a model can't do tool calling, setup switches it to JSON mode and saves that choice.
- **Fallbacks:** your other chat profiles back up the default, in order. A provider that's down, rate-limited or rejecting its key switches to the next one; a malformed request doesn't. Embeddings can run locally too (provider `local`, bge-small). Signing in with a consumer subscription (Claude Pro/Max, ChatGPT Plus) isn't offered; Anthropic's terms forbid it for third-party apps.

## Controlling your laptop

In local mode (on by default in the desktop app; otherwise `ATLAS_PLUGINS=["atlas.plugins.laptop"]`) Atlas has tools for the machine Atlas runs on: system status (battery, disk), list/find/read files, create folders, write new files, move, copy, delete (to Atlas's own trash, so it can be undone), open files, links and apps, list and close running apps, lock the screen, and read/set the clipboard.

- File tools stay inside `ATLAS_LAPTOP_ROOT` (default: your home folder) and never touch hidden folders, `AppData` or Atlas's data folder.
- Nothing overwrites: writes, moves and copies refuse an existing target, and each has an undo step.
- Deleting files and closing apps are destructive, so every plan must include an approval before them. System processes and Atlas itself can't be closed.
- There is deliberately no "run any shell command" tool.

## Searching your files by what's in them

`atlas.library` indexes folders of PDFs, images, screenshots, notes, Word/PowerPoint/Excel files, audio and video so you can find things by describing them ("the receipt from the café", "photo of the dog on the beach", "how much is the deposit", "the voice note about the dentist").

- **Office:** Word sections under their heading path, plus tables and pictures. PowerPoint slides with speaker notes. Excel sheets as markdown tables with the header repeated.
- **Audio and video:** Whisper large-v3-turbo produces time-stamped transcripts. Video adds a keyframe per shot (scene detection), with captions and on-screen OCR, so results jump to the moment. Needs ffmpeg on PATH.
- **Scans and tables:** pages are OCR'd at 220 dpi, with a second pass that re-reads ink bands the detector missed. Run-together OCR words are re-split ("Thedepositwill…" becomes "The deposit will…"). Tables are rebuilt from OCR boxes. Digital PDFs are read with pypdfium2; pdfplumber finds ruled tables from their lines and borderless ones by aligning text, only on pages that can hold one.
- **GPU:** models run in float16 on CUDA when available, and photos get the more detailed caption mode. One process should own the models on an 8 GB card.

```bash
pip install -e ".[library]"        # for an NVIDIA GPU, install torch from the CUDA index first
atlas library index --root ~/Documents --root ~/Pictures
atlas library search "security deposit"
atlas library watch --root ~/Documents     # keep the index current while files change
```

- **Routing:** each image is sorted by metadata, zero-shot labels from its own embedding, and a text-area detector. Photos get Florence-2 captions; documents, receipts and screenshots get OCR. PDFs are parsed from their text layer, and only pages without one are OCR'd. Tables become markdown, and figures are embedded as images.
- **Storage:** one SQLite file (`~/.atlas/library.db`) with FTS5 for keywords and sqlite-vec for the text space (bge-small) and image space (SigLIP 2). Each file is written in a single transaction.
- **Search:** both spaces plus keywords, merged by reciprocal rank fusion, then reranked by a cross-encoder. Results point inside files (page, OCR boxes).
- **Incremental:** unchanged files are skipped, renames are detected by content hash, and deleted files are removed. A watcher plus a periodic rescan keeps the index current.
- **In the app:** the Library screen adds folders (with a folder browser, per-folder file kinds, skip patterns and a
  newest-N cap), shows an estimate before the first scan, and follows the background job: progress, batches,
  ETA, pause, resume, stop. Preferences: gentle or fast, only while plugged in, watch for changes, rescan interval.
  Every file commits on its own, so quitting mid-scan loses nothing; the next start carries on.
- **Atlas tool:** `library__search` (on by default in the desktop app) lets plans find a file and then open,
  move or email it.
- **Demo:** `python examples/library_demo/make_sample.py`, then `build.py`, then `serve.py` (a search page with highlighted previews).
- **Tests:** `pytest -m models` runs the end-to-end suite with the real models (slow on CPU).
