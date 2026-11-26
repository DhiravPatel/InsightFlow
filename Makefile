# InsightFlow developer targets. All Python commands run through uv against uv.lock.
UV      ?= uv
RUN     := $(UV) run --frozen
PY      := .venv/bin/python

.PHONY: install lint types test test-offline eval licences doctor check

## install: sync every extra except llama-cpp-python (sdist that needs a C++ toolchain; ADR-009)
install:
	$(UV) sync --frozen --all-extras --no-install-package llama-cpp-python

## lint: ruff lint + format check + mypy --strict on src/
lint:
	$(RUN) ruff check .
	$(RUN) ruff format --check .
	$(RUN) mypy

types:
	$(RUN) mypy

## test: full pytest suite (in-process network guard is always on)
test:
	$(RUN) pytest -q

## test-offline: full suite with outbound network blocked at the OS level (ADR-010)
test-offline:
	scripts/run-offline.sh $(PY) -m pytest -q

## eval: golden-corpus evaluation harness -- not implemented yet (docs/PLAN.md M13)
eval:
	@echo "eval: the evaluation harness does not exist yet (docs/PLAN.md milestone M13)." >&2
	@exit 2

## licences: ZC-01 licence gate over uv.lock (needs `make install` so metadata is present)
licences:
	$(RUN) insightflow doctor --licences

## doctor: ZC-CFG-02 zero-cost attestation for the default profile
doctor:
	$(RUN) insightflow doctor --zero-cost

check: lint test test-offline licences doctor
