.PHONY: docs lock install lint typecheck test test-pg test-services check serve demo eval-plan up up-llm down migrate services smoke dist e2e

# backend/ is the Python API + worker; frontend/ is the static web app. Both deploy as their own images.
B := cd backend &&
PG_URL ?= postgresql+asyncpg://atlas:atlas@localhost:5432/atlas_test
REDIS_URL ?= redis://localhost:6379/15
LLM := -f docker-compose.yml -f deploy/compose.llm.yml

LOCK := uv pip compile pyproject.toml --universal --python-version 3.11 --generate-hashes -q --custom-compile-command "make lock"

lock:               ## re-pin backend/requirements/*.txt after changing dependencies (needs uv; keeps current pins)
	$(B) $(LOCK) --extra cloud -o requirements/cloud.txt
	$(B) $(LOCK) --extra dev --extra e2e -o requirements/dev.txt
	$(B) $(LOCK) --extra library -o requirements/desktop.txt
install:            ## dev install of the backend, from the lockfile
	$(B) pip install --require-hashes -r requirements/dev.txt && pip install --no-deps -e .
lint:               ## ruff, and a syntax check of every web-app module (node)
	$(B) ruff check src tests examples
	for f in frontend/public/js/*.js frontend/public/js/views/*.js; do node --input-type=module --check < $$f || exit 1; done
e2e:                ## the desktop app in a real Chrome/Edge (pip install -e "backend[e2e]")
	$(B) pytest -q -m e2e
typecheck:
	$(B) mypy
test:               ## SQLite only
	$(B) pytest -q
test-pg:            ## SQLite + Postgres/pgvector (needs a running Postgres with pgvector)
	$(B) ATLAS_TEST_PG_URL=$(PG_URL) pytest -q
test-services:      ## everything against the compose services: Postgres, Redis, Mailpit (make services first)
	$(B) ATLAS_TEST_PG_URL=$(PG_URL) ATLAS_TEST_REDIS_URL=$(REDIS_URL) ATLAS_TEST_SMTP_HOST=localhost pytest -q
docs:               ## rebuild the code docs from the code: docs/code-map/data.js and docs/reference/*.md
	python docs/code-map/build.py
check: lint typecheck test
	python docs/code-map/build.py --check
	cmp -s LICENSE backend/LICENSE && cmp -s NOTICE backend/NOTICE || (echo "backend/LICENSE or NOTICE is out of date: cp LICENSE NOTICE backend/" && exit 1)
serve:              ## the desktop app (single-user local mode); opens the browser
	$(B) atlas serve --open
dist:               ## build the wheel with the web app inside (pip install it anywhere, then `atlas serve --open`)
	rm -rf backend/src/atlas/web && cp -r frontend/public backend/src/atlas/web
	cp LICENSE NOTICE backend/
	$(B) python -m build --wheel
	rm -rf backend/src/atlas/web
eval-plan:          ## planning eval against local Ollama models: make eval-plan MODELS="qwen3:8b qwen2.5:7b"
	$(B) python -m evals.planning.run $(foreach m,$(or $(MODELS),qwen3:8b),--model $(m))
demo:               ## offline narrated walkthrough
	$(B) python examples/flight_delay/run.py
services:           ## only the backing services (Postgres, Redis, Mailpit)
	docker compose up -d --wait postgres redis mailpit
up:                 ## cloud stack: web on http://localhost:3000, API on :8080
	test -f deploy/cloud.env || python deploy/make_env.py
	docker compose up -d --build --wait
up-llm:             ## the same, plus a self-hosted model on your GPU as the default model
	test -f deploy/cloud.env || python deploy/make_env.py
	docker compose $(LLM) up -d --build --wait
smoke:              ## end-to-end check of the running stack
	python deploy/smoke.py
down:
	docker compose $(LLM) down
migrate:
	$(B) atlas migrate
