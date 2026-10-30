.PHONY: install lint typecheck test test-pg check serve demo up down migrate

PG_URL ?= postgresql+asyncpg://atlas:atlas@localhost:5432/atlas_test

install:            ## dev install
	pip install -e ".[dev]"
lint:
	ruff check src tests examples
typecheck:
	mypy
test:               ## SQLite only
	pytest -q
test-pg:            ## SQLite + Postgres/pgvector (needs a running Postgres with pgvector)
	ATLAS_TEST_PG_URL=$(PG_URL) pytest -q
check: lint typecheck test
serve:              ## local mode on http://127.0.0.1:8000/docs
	atlas serve
demo:               ## offline narrated walkthrough
	python examples/flight_delay/run.py
up:                 ## cloud stack in Docker
	docker compose up --build -d
down:
	docker compose down
migrate:
	atlas migrate
