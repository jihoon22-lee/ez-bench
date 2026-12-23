.PHONY: setup build test test-unit test-docker test-web test-ui lint format check-docs serve clean

setup:
	uv sync
	cd web && bun install --frozen-lockfile

build:
	cd web && bun run build

lint:
	uv run ruff check src tests scripts
	cd web && bun run typecheck

format:
	uv run ruff format src tests scripts
	cd web && bun run format

test-unit:
	uv run pytest -v -m "not docker_e2e" --ignore=tests/test_harbor_docker_e2e.py

test-docker:
	uv run pytest -v tests/test_harbor_docker_e2e.py

test:
	uv run pytest -v
	$(MAKE) test-web

test-web:
	cd web && bun run test

test-ui: build
	cd web && bun run test:ui

check-docs:
	python3 scripts/check-release-docs.py

serve:
	uv run ez-bench serve --host 127.0.0.1 --port 8785

clean:
	rm -rf web/dist .pytest_cache .ruff_cache dist build
