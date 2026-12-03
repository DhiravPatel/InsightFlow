# InsightFlow developer targets. All Python commands run through uv against uv.lock.
UV      ?= uv
RUN     := $(UV) run --frozen
PY      := .venv/bin/python

.PHONY: install lint types test test-offline eval eval-baseline licences doctor check \
	ts-install ts-build ts-test ts-test-offline ts-licences contract contract-check php-test adoption \
	release-dry-run fault compat smoke security-report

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

## eval-calibration: ACC-T06 study: the corpus on 4 fixture variants, pooled, 5-fold by case (slow)
eval-calibration:
	scripts/run-offline.sh $(PY) -m insightflow.cli.main eval run --out .insightflow/eval-calibration \
		--variant 7:tiny --variant 1009:tiny --variant 42:small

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

## ts-install: TypeScript workspace from pnpm-lock.yaml (Playwright uses its cached Chromium)
ts-install:
	pnpm install --frozen-lockfile

## ts-build: @insightflow/sdk (tsc) and @insightflow/ui (esbuild bundles + types)
ts-build:
	pnpm --filter @insightflow/sdk build
	cd packages/ui && node build.mjs
	cd packages/browser && node build.mjs

## ts-test: SDK unit/contract tests, UI bundle check, Playwright + axe suite
ts-test: ts-build
	cd packages/sdk-ts && node --test --test-reporter=dot "dist/test/**/*.test.js"
	cd packages/ui && node scripts/check-bundle.mjs && npx playwright test --reporter=line
	cd packages/ui && npx playwright test -c playwright.studio.config.ts --reporter=line
	cd packages/browser && node scripts/check-bundle.mjs && npx playwright test --reporter=line

## ts-test-offline: the same suites with outbound network blocked at the OS level
ts-test-offline: ts-build
	cd packages/sdk-ts && ../../scripts/run-offline.sh node --test --test-reporter=dot "dist/test/**/*.test.js"
	cd packages/ui && ../../scripts/run-offline.sh npx playwright test --reporter=line
	cd packages/ui && ../../scripts/run-offline.sh npx playwright test -c playwright.studio.config.ts --reporter=line
	cd packages/browser && ../../scripts/run-offline.sh npx playwright test --reporter=line

## ts-licences: ZC-01 gate over every installed npm package (same SPDX policy as Python)
ts-licences:
	$(PY) scripts/check_node_licences.py

## php-test: PHP client unit tests (no Composer needed)
php-test:
	php packages/php/tests/run.php

## adoption: run the XIII.2 adoption path on the three example hosts, write docs/eval/adoption-path.md
adoption: ts-build
	$(PY) scripts/adoption_path.py

## contract: regenerate the TS contract (schema, types, fixtures) from the pydantic models
contract:
	$(PY) scripts/export_contract.py

contract-check:
	$(PY) scripts/export_contract.py --check

## fault: M20 fault-injection suite (SIGKILL, migration kill, corruption, outages, deadlines)
fault:
	$(RUN) pytest -q tests/fault

## compat: measure the connector compatibility matrix, write docs/compatibility.md
compat:
	$(PY) scripts/compat_matrix.py

## smoke: T1-T4 topology smoke tests against the profile S budget, write docs/eval/smoke-profile-s.md
smoke:
	scripts/run-offline.sh $(PY) scripts/smoke_topologies.py

## security-report: run the Part XV control tests offline, write docs/eval/security-report.md
security-report:
	scripts/run-offline.sh $(PY) scripts/security_report.py

## release-dry-run: reproducible wheel+sdist, SBOM, licence reports, attestation, SHA256SUMS
release-dry-run:
	scripts/run-offline.sh $(PY) scripts/release_dry_run.py --out dist/release

check: lint test test-offline eval licences doctor contract-check ts-licences ts-test-offline
