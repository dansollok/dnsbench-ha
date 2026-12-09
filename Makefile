# DNSBench developer commands. Run from the repository root.
# Every target works in a fresh checkout after `make setup`.

SHELL    := /bin/bash
APP      := dnsbench
RUN      := cd $(APP) && uv run
PW_NODE   = $(shell cd $(APP) && uv run python -c "import playwright,os;print(os.path.join(os.path.dirname(playwright.__file__),'driver','node'))")
ENGINE   := src/dnsbench/wire.py,src/dnsbench/plan.py,src/dnsbench/scheduler.py,src/dnsbench/stats.py,src/dnsbench/analysis.py
export DNSBENCH_ARTIFACTS := $(CURDIR)/artifacts

.PHONY: help setup fmt lint typecheck jscheck test lock lock-check wheels-check ha-check \
        e2e container-test public-smoke verify demo images clean

help:
	@echo "make setup           install Python deps (uv) and Chromium for Playwright"
	@echo "make lint            ruff format check, ruff lint, mypy --strict, JS syntax"
	@echo "make test            unit + integration tests with branch coverage gate"
	@echo "make e2e             Playwright browser tests through an Ingress-like proxy"
	@echo "make container-test  build native image, run it on an isolated Docker network"
	@echo "make verify          all mandatory checks; fails if any of them cannot run"
	@echo "make public-smoke    optional: a few lookups against public resolvers"
	@echo "make demo            local UI with labelled TEST fixtures on http://127.0.0.1:8765/"

setup:
	cd $(APP) && uv sync --frozen
	cd $(APP) && uv run playwright install chromium

fmt:
	$(RUN) ruff format .
	$(RUN) ruff check --fix .

lint: jscheck
	$(RUN) ruff format --check .
	$(RUN) ruff check .
	$(RUN) mypy

typecheck:
	$(RUN) mypy

jscheck:
	$(PW_NODE) --check $(APP)/src/dnsbench/web/static/app.js

test:
	$(RUN) pytest -q --cov=dnsbench --cov-branch --cov-report=term --cov-report=xml
	$(RUN) coverage report --include="$(ENGINE)" --fail-under=90

lock:
	cd $(APP) && uv lock
	cd $(APP) && uv export --format requirements-txt --no-dev --no-emit-project --frozen -q -o requirements.lock

lock-check:
	cd $(APP) && uv lock --check
	cd $(APP) && diff -u <(grep -v '^#' requirements.lock) \
	  <(uv export --format requirements-txt --no-dev --no-emit-project --frozen -q | grep -v '^#') \
	  || { echo "requirements.lock is stale: run 'make lock'"; exit 1; }

wheels-check:
	rm -rf artifacts/wheels
	@for a in aarch64 x86_64; do \
	  (cd $(APP) && uv run --with pip python -m pip download -q --only-binary=:all: \
	    --platform musllinux_1_2_$$a --platform musllinux_1_1_$$a --python-version 3.13 \
	    --implementation cp --require-hashes -r requirements.lock \
	    -d ../artifacts/wheels/$$a) || exit 1; \
	  echo "$$a: $$(ls artifacts/wheels/$$a | wc -l) binary wheels with matching hashes"; \
	done
	rm -rf artifacts/wheels

ha-check:
	$(RUN) pytest -q tests/test_ha_config.py

e2e:
	$(RUN) pytest -q -m e2e

container-test:
	$(RUN) pytest -q -s -m container

public-smoke:
	cd $(APP) && DNSBENCH_PUBLIC_DNS=1 uv run pytest -q -m public

verify: lint lock-check wheels-check test ha-check e2e container-test
	@echo "verify: all mandatory checks passed"

demo:
	$(RUN) python -m dnsbench.devtools.demo --port 8765 --data data-dev --fast

images:
	$(RUN) python ../tools/render_images.py

clean:
	rm -rf artifacts dnsbench/.pytest_cache dnsbench/.mypy_cache dnsbench/.ruff_cache \
	  dnsbench/.coverage dnsbench/coverage.xml dnsbench/data-dev
