# Contributing to pytest-test-observer

This document is for people modifying the plugin itself. For end-user docs see [`README.md`](./README.md).

## Prerequisites

- [`uv`](https://docs.astral.sh/uv/) >= 0.10
- Python >= 3.10
- Docker (for ClickHouse integration & smoke verification)

## Setup & local checks

```bash
# Sync locked dev environment and install pre-commit / pre-push hooks
make install

# Format, lint, and type-check
make format
make lint
make typecheck

# Run unit tests and branch coverage (90% minimum gate)
make test
make coverage
```

## ClickHouse integration & load tests

Start the local ClickHouse + Grafana stack and run the full integration suite:

```bash
docker compose up -d
make smoke

# Optional: run single-process + xdist load verification
LOADTEST_COUNT=1000 uv run python loadtest/run_loadtest.py
```

Open Grafana on localhost to inspect the dashboards: <http://localhost:3000/> (`admin` / `admin`).
