# InsightFlow developer targets. All Python commands run through uv against uv.lock.
UV      ?= uv
RUN     := $(UV) run --frozen
PY      := .venv/bin/python

.PHONY: install lint types test test-offline eval eval-baseline licences doctor check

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

## eval: golden corpus (RST + RTL packs) offline; fails on regressions vs the baseline (EV-05)
eval:
	scripts/run-offline.sh $(PY) -m insightflow.cli.main eval run --out .insightflow/eval \
		--baseline tests/golden/eval_baseline.json --waivers tests/golden/eval_waivers.txt

## eval-baseline: refresh the committed baseline after an intended change (review the diff!)
eval-baseline:
	$(RUN) insightflow eval run --out .insightflow/eval
	cp .insightflow/eval/outcomes.json tests/golden/eval_baseline.json

## licences: ZC-01 licence gate over uv.lock (needs `make install` so metadata is present)
licences:
	$(RUN) insightflow doctor --licences

## doctor: ZC-CFG-02 zero-cost attestation for the default profile
doctor:
	$(RUN) insightflow doctor --zero-cost

check: lint test test-offline eval licences doctor
