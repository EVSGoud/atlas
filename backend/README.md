# Atlas backend

The Python API (`atlas serve`) and background worker (`atlas worker`), one image for both.
See the [main README](../README.md) for what Atlas does.

```
pip install -e ".[dev]"        # from this folder
pytest -q                      # SQLite; ATLAS_TEST_PG_URL / _REDIS_URL / _SMTP_HOST add the real services
ATLAS_WEB_DIR=../frontend/public atlas serve    # local mode, with the web UI at http://127.0.0.1:8000/app/
docker build -t atlas-backend .
```

Layout: `src/atlas/` (api, services, domain, infra, workers, library, plugins, integrations),
`tests/`, `examples/` (demo plugins and scripts), `alembic.ini` + `src/atlas/infra/db/migrations/`.
