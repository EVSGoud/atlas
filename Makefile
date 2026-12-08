.PHONY: docs lock install lint typecheck test check serve demo eval-plan migrate dist e2e

# backend/ is the Python app; frontend/ is the static web app it serves. Everything runs on this computer.
B := cd backend &&

LOCK := uv pip compile pyproject.toml --universal --python-version 3.11 --generate-hashes -q --custom-compile-command "make lock"

lock:               ## re-pin backend/requirements/*.txt after changing dependencies (needs uv; keeps current pins)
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
test:
	$(B) pytest -q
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
migrate:
	$(B) atlas migrate
