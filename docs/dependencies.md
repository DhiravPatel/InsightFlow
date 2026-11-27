# Dependencies and licences

Policy: ADR-009 (docs/DECISIONS.md). Gate: `make licences` (`insightflow doctor --licences`),
which reads every package pinned in `uv.lock` and classifies its licence from installed
metadata, falling back to reviewed entries in `licence-overrides.toml`.

## Direct dependencies

| Package | Why | Extra / group | Licence | Network calls |
|---|---|---|---|---|
| sqlglot | SQL AST, dialect compile, safety checks | core | MIT | none |
| duckdb | cache, file sources, fixtures | core | MIT | none (extension autoinstall disabled, ADR-007/008) |
| pydantic | contracts (config, IR, response) | core | MIT | none |
| jsonschema | closed-schema validation of model output | core | MIT | none |
| PyYAML | config, semantic model | core | MIT | none |
| sqlite-vec | optional vector index | `[vector]` | MIT OR Apache-2.0 | none |
| onnxruntime | optional local embeddings | `[embed]` | MIT | none |
| llama-cpp-python | optional local LLM | `[llm]` | MIT | none (not installed in CI: sdist needing C++ build) |
| pypdf, pdfplumber, python-docx, openpyxl | document extraction | `[docs]` | BSD-3-Clause / MIT / MIT / MIT | none |
| starlette, fastapi, uvicorn | optional sidecar / studio | `[server]` | BSD-3-Clause / MIT / BSD-3-Clause | loopback listener only |
| statsmodels | optional forecasting | `[forecast]` | BSD-3-Clause | none |
| ruff, mypy, pytest, hypothesis, types-PyYAML | dev tools | `dev` group | MIT / MIT / MIT / MPL-2.0 / Apache-2.0 | none |
| hatchling | build backend | build | MIT | none |

Not chosen: `hnswlib` (no wheels for current Pythons; sqlite-vec covers the `[vector]` extra);
`psycopg` (LGPL-3.0, outside the allow-list; see ADR-008 for PostgreSQL options).

TypeScript: the pnpm workspace has no dependencies yet.

Phase 1 (M1–M5) and Phase 2 (M6–M9) added no dependencies; they use only the core set above plus the stdlib.

Phase 3 (M10–M13) added **no package dependency**. One vendored, test-only data file:

| File | Version | Licence | Used by | Network calls |
|---|---|---|---|---|
| `tests/fixtures/vendor/vega-lite-v5.schema.json` (+ `VEGA-LITE-LICENSE.txt`) | Vega-Lite 5.21.0, sha256 `232e45dd9e4c0bee6343980bde40ef0666898a884dde6d244e2647c1e12d26fd` | BSD-3-Clause | `tests/unit/charts/test_charts.py` validates every produced spec offline with `jsonschema` (Draft 7) | none; not shipped in the wheel |

## Full lockfile report

Generated on 2026-11-26 by `uv run insightflow doctor --licences --format markdown` on macOS
arm64, Python 3.13, after `make install`. Rows with source `override` come from
`licence-overrides.toml`.

| Package | Version | Licence | Source | Verdict | Note |
|---|---|---|---|---|---|
| annotated-doc | 0.0.7 | MIT | License-Expression | allowed |  |
| annotated-types | 0.8.0 | MIT | License-Expression | allowed |  |
| anyio | 4.16.0 | MIT | License-Expression | allowed |  |
| ast-serialize | 0.13.1 | MIT | License-Expression | allowed |  |
| attrs | 26.1.0 | MIT | License-Expression | allowed |  |
| cffi | 2.1.1 | MIT-0 | License-Expression | allowed |  |
| charset-normalizer | 3.5.3 | MIT | License | allowed |  |
| click | 8.5.1 | BSD-3-Clause | License-Expression | allowed |  |
| colorama | 0.4.6 | BSD-3-Clause | override | allowed | not installed; override reviewed 2026-11-26: Windows-only transitive dependency (pytest/click markers), never installed on macOS/Linux CI; upstream LICENSE.txt is BSD-3-Clause. NEEDS-HUMAN-SIGNOFF (not verified from metadata in this environment). |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | License-Expression | allowed |  |
| diskcache | 5.6.3 | Apache-2.0 | License | allowed |  |
| duckdb | 2.0.1 | MIT | classifier | allowed |  |
| et-xmlfile | 2.0.0 | MIT | License | allowed |  |
| fastapi | 0.165.0 | MIT | License-Expression | allowed |  |
| flatbuffers | 25.12.19 | Apache-2.0 | License | allowed |  |
| formulaic | 1.2.2 | MIT | License-Expression | allowed |  |
| h11 | 0.16.0 | MIT | License | allowed |  |
| hypothesis | 6.170.17 | MPL-2.0 | License-Expression | allowed |  |
| idna | 3.20 | BSD-3-Clause | License-Expression | allowed |  |
| iniconfig | 2.3.1 | MIT | License-Expression | allowed |  |
| interface-meta | 2.0.1 | MIT | License | allowed |  |
| jinja2 | 3.1.6 | BSD-3-Clause OR BSD-2-Clause | classifier | allowed |  |
| jsonschema | 4.26.0 | MIT | License-Expression | allowed |  |
| jsonschema-specifications | 2025.9.1 | MIT | License-Expression | allowed |  |
| librt | 0.17.0 | MIT | License-Expression | allowed |  |
| llama-cpp-python | 0.3.38 | MIT | override | allowed | not installed; override reviewed 2026-11-26: sdist PKG-INFO 'License: MIT' and LICENSE.md (MIT, (c) 2023 Andrei Betlen) read from uv cache; not installed in CI because it is an sdist needing a C++ build |
| lxml | 6.1.3 | BSD-3-Clause | License | allowed |  |
| markupsafe | 3.0.4 | BSD-3-Clause | License-Expression | allowed |  |
| mypy | 2.4.1 | MIT | License-Expression | allowed |  |
| mypy-extensions | 1.2.0 | MIT | License-Expression | allowed |  |
| narwhals | 2.29.0 | MIT | License-Expression | allowed |  |
| numpy | 2.4.6 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | override | allowed | installed 2.5.5; override reviewed 2026-11-26: lock fork; installed numpy 2.5.5 License-Expression is this expression; the 2.4.6 fork is metadata-verified by the Python 3.11 CI licence job |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | License-Expression | allowed |  |
| onnxruntime | 1.32.0 | MIT | License | allowed |  |
| openpyxl | 3.1.5 | MIT | License | allowed |  |
| opentelemetry-api | 1.45.2 | Apache-2.0 | License-Expression | allowed |  |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | License-Expression | allowed |  |
| pandas | 3.1.1 | BSD-3-Clause | License-Expression | allowed |  |
| pathspec | 1.1.1 | MPL-2.0 | classifier | allowed |  |
| patsy | 1.0.3 | BSD-2-Clause | License | allowed |  |
| pdfminer-six | 20260107 | MIT | License-Expression | allowed |  |
| pdfplumber | 0.11.11 | MIT | classifier | allowed |  |
| pillow | 13.0.0 | MIT-CMU | License-Expression | allowed |  |
| pluggy | 1.7.0 | MIT | License | allowed |  |
| protobuf | 7.36.2 | BSD-3-Clause | License | allowed |  |
| pycparser | 3.12 | BSD-3-Clause | License-Expression | allowed |  |
| pydantic | 2.14.4 | MIT | License-Expression | allowed |  |
| pydantic-core | 2.50.5 | MIT | License-Expression | allowed |  |
| pygments | 2.21.0 | BSD-2-Clause | License-Expression | allowed |  |
| pypdf | 7.1.1 | BSD-3-Clause | License-Expression | allowed |  |
| pypdfium2 | 5.15.2 | Apache-2.0 OR BSD-3-Clause | override | allowed | override reviewed 2026-11-26: metadata 'BSD-3-Clause, Apache-2.0, dependency licenses'; dist-info LICENSES/ = Apache-2.0, BSD-3-Clause, CC-BY-4.0 (docs/data); BUILD_LICENSES/ for bundled PDFium deps are permissive, except musl wheels which bundle libgcc/libstdc++ under GPL-3.0 WITH GCC-exception-3.1 (runtime exception permits embedding). NEEDS-HUMAN-SIGNOFF. Only pulled by the optional [docs] extra via pdfplumber. |
| pytest | 9.2.0 | MIT | License-Expression | allowed |  |
| python-dateutil | 4.0.0 | BSD-3-Clause | License-Expression | allowed |  |
| python-docx | 1.2.0 | MIT | License | allowed |  |
| pyyaml | 6.0.4 | MIT | License | allowed |  |
| referencing | 0.37.0 | MIT | License-Expression | allowed |  |
| rpds-py | 2026.9.1 | MIT | License-Expression | allowed |  |
| ruff | 0.17.6 | MIT | License-Expression | allowed |  |
| scipy | 1.17.1 | BSD-3-Clause | override | allowed | installed 1.18.1; override reviewed 2026-11-26: lock fork; installed scipy 1.18.1 classifier 'BSD License' with BSD-3-Clause LICENSE.txt; the 1.17.1 fork is metadata-verified by the Python 3.11 CI licence job |
| scipy | 1.18.1 | BSD-3-Clause OR BSD-2-Clause | classifier | allowed |  |
| sortedcontainers | 2.4.0 | Apache-2.0 | License | allowed |  |
| sqlglot | 30.35.0 | MIT | License-Expression | allowed |  |
| sqlite-vec | 0.1.9 | MIT OR Apache-2.0 | override | allowed | override reviewed 2026-11-26: metadata free text 'MIT License, Apache License, Version 2.0' (dual licence); wheel ships no licence file |
| starlette | 1.10.0 | BSD-3-Clause | License-Expression | allowed |  |
| statsmodels | 0.15.0 | BSD-3-Clause | License-Expression | allowed |  |
| types-pyyaml | 6.0.12.20261122 | Apache-2.0 | License-Expression | allowed |  |
| typing-extensions | 4.16.0 | PSF-2.0 | License-Expression | allowed |  |
| typing-inspection | 0.4.5 | MIT | License-Expression | allowed |  |
| tzdata | 2026.6 | Apache-2.0 | License | allowed |  |
| uvicorn | 0.54.0 | BSD-3-Clause | License-Expression | allowed |  |
| wrapt | 2.5.2 | BSD-2-Clause | License-Expression | allowed |  |
