# Atlas backend

The Python app (`atlas serve`): the API, the planner and executor, the tools and the file library, on this computer.
See the [main README](../README.md) for what Atlas does.

```
pip install -e ".[dev]"        # from this folder
pytest -q                      # every test gets its own SQLite database
ATLAS_WEB_DIR=../frontend/public atlas serve    # the web UI at http://127.0.0.1:8000/app/
```

Layout: `src/atlas/` (api, services, domain, infra, library, plugins, integrations),
`tests/`, `examples/` (demo plugins and scripts), `alembic.ini` + `src/atlas/infra/db/migrations/`.
