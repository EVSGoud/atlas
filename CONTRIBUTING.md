# Contributing to Atlas

Thanks for helping. Bug reports, fixes, new tools and docs are all welcome.

## Getting set up

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
make install                                          # pinned: backend/requirements/dev.txt, then Atlas itself
pip install -e "backend[library]"                     # the file library (torch, ~3 GB); pinned: requirements/desktop.txt
make check                                            # ruff + mypy + the test suite (SQLite)
make serve                                            # the app at http://127.0.0.1:8000/app/
```

`make test-services` (after `make services`) also runs the tests against real Postgres, Redis and SMTP.
The library's model tests are slow and need the `library` extra: `cd backend && pytest -m models`.

## Layout

| Folder | What's there |
|---|---|
| `backend/src/atlas/` | the Python app: `api/` (HTTP), `services/` (use cases), `domain/` (pure logic), `infra/` (database, LLMs, adapters), `library/` (file search), `plugins/` (built-in tools) |
| `backend/tests/` | `unit/` and `integration/` tests |
| `frontend/public/` | the web app: plain HTML, CSS and JavaScript modules, no build step |
| `deploy/` | the self-hosted server setup (Docker Compose, env template, smoke test) |
| `docs/` | architecture notes |

`docs/ARCHITECTURE.md` explains how a request becomes a plan and how the plan runs.

## Making a change

1. Open an issue first for anything bigger than a small fix, so we can agree on the approach.
2. Keep pull requests focused: one change, with tests. Bug fixes come with a test that fails without the fix.
3. Match the code around you. `ruff check` and `mypy` must pass, and the test suite must stay green.
4. Changes to the database schema need an Alembic migration in `backend/src/atlas/infra/db/migrations/versions/`.
5. Anything touching auth, the laptop tools, tool execution or stored secrets gets an extra review. See
   `SECURITY.md` for what we care about.

## Dependencies

Atlas is Apache-2.0. New dependencies must have a compatible licence (MIT, BSD, Apache-2.0, ISC, MPL-2.0
or similar). GPL and AGPL packages can't be added, because the desktop build bundles its dependencies.

## Licence of contributions

By contributing, you agree that your contributions are licensed under the Apache License 2.0, as
described in section 5 of the licence.
