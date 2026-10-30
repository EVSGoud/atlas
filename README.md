# Atlas

A multi-user AI assistant that plans before it acts. Users bring their own LLM, connect their own apps and MCP servers, and get each request turned into a validated plan. The plan runs with checks before every step, repairs itself when surprises happen, and rolls back what the user rejects.

Run it **locally** on one computer (SQLite, no services to install) or as a **cloud service** (Postgres + pgvector, Redis workers). One codebase; `ATLAS_MODE` picks the mode.

- **Bring your own model:** Anthropic, OpenAI, or any OpenAI-compatible URL (Ollama, LM Studio, vLLM, OpenRouter, Groq, Azure…), per user, with encrypted keys. Embeddings are bring-your-own too.
- **Semantic tool registry:** tools from MCP servers, OpenAPI specs and built-ins are scanned, enriched by an LLM, split into searchable views and embedded. Discovery is hybrid (BM25 + vectors); a session cache keeps a fixed budget of tools in play.
- **DAG planner and executor:** parallel steps, preemptive checks, a reactive repair ladder (contingency → scoped LLM repair → user), and saga rollback.
- **Per-user separation** enforced in the data layer: tools, runs, sessions, credentials, policies and audit logs.
- **Production basics:** JWT auth with refresh rotation, roles, rate limits, Alembic migrations, structured logging, Docker, CI.

Read [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for how it fits together.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
make demo        # offline narrated run of the flight-delay scenario (scripted LLM, mock apps)
make check       # ruff + mypy + tests
atlas serve      # API at http://127.0.0.1:8000/docs, data in ~/.atlas
```

Then register (the first account becomes admin), log in, and add a model:

```bash
curl -X POST localhost:8000/v1/models -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' -d '{
  "name": "local llama", "provider": "openai_compatible", "role": "main",
  "model": "llama3.1", "base_url": "http://localhost:11434/v1", "structured_mode": "json"}'
```

## Run as a cloud service

```bash
cp .env.example .env     # set ATLAS_SECRET_KEY and ATLAS_ENCRYPTION_KEY
docker compose up --build
```

This starts Postgres with pgvector, Redis, a one-shot `atlas migrate`, the API and a worker. Scale the `api` and `worker` services independently.

## API (v1)

| Area | Endpoints |
|---|---|
| Auth | `POST /v1/auth/register` · `login` · `refresh` · `logout` · `devices` |
| Models | `GET/POST /v1/models` · `POST /v1/models/{id}/test` · `DELETE /v1/models/{id}` |
| Connections | `GET /v1/connections` · `PUT/DELETE /v1/connections/{auth_ref}` |
| Tools | `GET /v1/tools` · `GET /v1/tools/search?q=` · `PATCH /v1/tools/{id}` · `GET/POST /v1/tools/servers` · `POST /v1/tools/servers/{id}/refresh` · `POST /v1/tools/openapi` |
| Policies | `GET/POST /v1/policies` · `DELETE /v1/policies/{id}` · `GET /v1/policies/audit` |
| Chat & runs | `POST /v1/chat` · `GET /v1/runs` · `GET /v1/runs/{id}` · `/trace` · `POST /approve` · `/answer` · `/undo` |

Runs execute in the background: `POST /v1/chat` returns at once with a run id; poll `GET /v1/runs/{id}`. Add `?wait=true` to block until the run pauses or finishes.

## Layout

```
src/atlas/
  api/            FastAPI app, deps, /v1 routers
  core/           settings, security (encryption, URL checks), errors, logging
  domain/         pure logic: models, policy, validator, refs, session cache, journal, guardrails
  services/       assistant, planner, executor, reactive, catalog, onboarding, models, connections,
                  policies, auth, search/ (router, multi-view tool index, BM25)
  infra/          db/ (ORM, repositories, Alembic migrations), adapters/ (native, http, mcp),
                  llm/ (providers, prompts), embeddings/, queue/
  workers/        arq worker
  container.py    composition root
  cli.py          atlas serve | migrate | worker | create-admin
examples/flight_delay/   demo plugin (mock apps, scripted LLM) + narrated run
tests/unit · tests/integration   (integration runs on SQLite, and on Postgres when ATLAS_TEST_PG_URL is set)
```

## Extending with your own built-in tools

Write a plugin module and list it in `ATLAS_PLUGINS`:

```python
def register(container):
    @container.natives.tool("weather", "forecast", "Get the forecast for a city.",
                            capabilities=["weather forecast"], example_queries=["will it rain tomorrow"])
    async def forecast(city: str): ...
```

Users add MCP servers and OpenAPI specs at runtime through the API; those tools stay private to the user who added them.
