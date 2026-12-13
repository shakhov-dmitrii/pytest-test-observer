UV ?= uv
CH_PASSWORD ?=

.PHONY: install test lint typecheck format coverage build clean smoke example

install:
	$(UV) sync --locked
	$(UV) run pre-commit install

test:
	$(UV) run pytest -v

lint:
	$(UV) run ruff check .

typecheck:
	$(UV) run mypy

format:
	$(UV) run ruff format .

coverage:
	$(UV) run coverage erase
	$(UV) run coverage run -m pytest -q
	$(UV) run coverage combine
	$(UV) run coverage report

build:
	$(UV) build

clean:
	rm -rf dist build .pytest_cache .ruff_cache .mypy_cache htmlcov .coverage .coverage.* coverage.xml
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type d -name "*.egg-info" -prune -exec rm -rf {} +

smoke: ## Assert delivery contracts against local ClickHouse
	PYTEST_OBSERVER_INTEGRATION_URL=localhost:8123 PYTEST_OBSERVER_INTEGRATION_PASSWORD="$(CH_PASSWORD)" $(UV) run pytest tests/ -v

example:
	cd examples/basic && $(UV) sync && ($(UV) run pytest -v || true)
