# Operations runbook

For whoever runs InsightFlow on an existing host. Everything here is local and free: no paid
monitoring, paging, backup or secret-manager product is needed (ZC-07). Commands assume
`insightflow.yaml` is the config file.

## Health and monitoring (ZC-OPS-03)

| What | How |
|---|---|
| Zero-cost attestation | `insightflow doctor --zero-cost` (exit 1 if anything is outside the profile) |
| Licences | `insightflow doctor --licences` |
| Host sizing | `insightflow doctor --sizing` |
| Liveness (sidecar) | `GET /v1/health` → `{"status": "ok"}`; 503 while closing |
| Metrics (sidecar) | set `observability.metrics_endpoint: true`, scrape `GET /v1/metrics` from the same host |
| Audit chain | `insightflow audit-verify --config insightflow.yaml` (exit 1 if tampered) |

Metrics: `insightflow_ask_total{status,route}`, `insightflow_ask_duration_seconds{route}`
(histogram), `insightflow_source_errors_total{code}`, `insightflow_answer_cache_bytes`,
`insightflow_answer_cache_errors_total`, `insightflow_build_info{version}`. Labels never
carry tenant, user, question or SQL text.

### Alerts (ZC-OPS-04)

InsightFlow raises its own alerts. They are always logged on the `insightflow.alerts` logger
with `event: "alert"`, and are optionally POSTed to an endpoint you own:

```yaml
observability:
  alerts:
    webhook_url: http://127.0.0.1:9100/insightflow-alerts   # loopback under profile zero_cost
    secret_env: IF_ALERT_SECRET     # optional; HMAC-SHA256 in X-InsightFlow-Signature
    min_severity: warning           # info | warning | critical
    dedupe_seconds: 600
```

| Kind | Severity | Meaning |
|---|---|---|
| `security.differencing` | critical | A principal's answers reveal a group below the minimum size (SEC2-06) |
| `audit.chain_broken` | critical | `audit-verify` found tampering |
| `source.unavailable` | warning | A source could not answer (outage, credentials, file gone) |
| `cache.recovered` | warning | The answer-cache file was unreadable; it was set aside and rebuilt |
| `drift.regression`, `drift.confident_wrong`, `drift.calibration_drift` | warning | `corpus replay` alerts |
| `config.reload_failed` | warning | A SIGHUP reload was rejected; the old config stays |

The body is `{"kind", "severity", "summary", "details", "at", "source"}`. Details never hold
question text, SQL or data values.

Suggested alert rules in the host's existing scraper:
- `rate(insightflow_source_errors_total[5m]) > 0`: the source is failing.
- `insightflow_answer_cache_errors_total` increasing: the cache file is unhealthy. Answers
  still work, but check the disk.
- p95 of `insightflow_ask_duration_seconds` above the profile target (S: 1.5 s plus DB time).

## Backups and restore (ZC-OPS-01, ZC-OPS-02)

```sh
insightflow backup  --config insightflow.yaml --dest /backups/catalog-$(date +%F).db
insightflow migrate --config insightflow.yaml --dry-run     # before an upgrade
insightflow migrate --config insightflow.yaml               # writes a pre-migration backup
```

The backup is a consistent online snapshot. It never overwrites an existing file. Your
existing backup job picks it up from there.

**The store is corrupt** (`IF-STORE-CORRUPT` on start):
1. Stop every process that uses the store.
2. Run `insightflow restore --config insightflow.yaml --from /backups/catalog-<date>.db`.
   The backup is checked first. The damaged file is kept as `catalog.db.corrupt-<time>`,
   for forensics.
3. Start again, then run `insightflow audit-verify`.

Anything written after the backup was taken is lost: approvals, feedback, audit events. Back
up at least daily.

**An interrupted migration** (crash or kill) leaves the store at the previous version,
because each migration commits with its version row. Run `insightflow migrate` again.

**The answer cache is corrupt.** No action is needed. The file is moved aside as
`cache.duckdb.corrupt-<time>` and a fresh cache is created. Delete old `.corrupt-*` files
when convenient.

## Credentials and rotation (ZC-OPS-05)

Connector `dsn` can be a path, a URL, `env:VAR`, or `secretfile:/run/secrets/pos.dsn`.
`secretfile:` is a file holding the DSN; use it for rotation without a restart:

1. Change the password at the database. Grant the new credential `SELECT` only.
2. Write the new DSN into the secret file.
3. Reload: send `kill -HUP <sidecar pid>`, or call `client.reload_secrets()` when embedded.
   In-flight queries finish on the old connection. A broken config is rejected, and the old
   one stays active; check the logs for `sidecar.reload_failed`.

Credentials should be read-only. `insightflow connect --config insightflow.yaml --source pos`
reports whether the credential could write, and how to fix it.

## CSV / Parquet folder sources (IF-SYS-019)

```yaml
connectors:
  - {id: exports, kind: files, dsn: /data/exports}   # *.csv, *.csv.gz, *.parquet, or a folder of parquet
```

- **Views:** each file becomes a view named after the file, and a folder of Parquet files
  becomes one partitioned view. Files are read in place; nothing is imported.
- **Sealed engine:** it can read only this folder and runs only single `SELECT`
  statements. Other paths on disk, `http(s)://`, extension installs and writes (`COPY`,
  `ATTACH`, `EXPORT`) are refused.
- **What is not served:** symbolic links, names containing `* ? [ ] { }`, files under
  `_*` or `.*` folders inside a dataset (Spark `_temporary`, `_delta_log`), and two files
  that would share a view name (`orders.csv` and `orders.parquet`: rename one). A
  partitioned dataset is refused when the folder path above it holds `key=value`
  segments. `insightflow connect` lists every skipped file and the reason.
- **Types:** CSV column types come from a full scan of each file, done when the source opens
  and again when the file changes.
- **Cache freshness:** replacing, adding, removing or renaming a file, or a partition
  folder, changes the data version, so cached answers for it are not reused. The views
  pick up new partitions on the next question.
- **Least privilege:** make the folder read-only for the InsightFlow user; `insightflow
  connect` warns when it is writable.

## Private evaluation cases (EV-06)

`insightflow eval private --config insightflow.yaml` runs your own golden questions from
`insightflow/eval/*.yaml` against your sources. It works on a copy of the metadata store,
with the cache off. The report is `.insightflow/eval-private/report.md`, readable only by
you. To catch regressions, pass a previous `outcomes.json` as `--baseline`; the report's
own `outcomes.json` works too, because a regression stays one until the case passes again.
The command exits 2 on regressions and 1 if the baseline is missing or not an outcomes
file. A pinned `now` without an offset (`--now 2026-11-01`) is read in each case
principal's timezone. The run never opens the live answer cache, so it is safe next to a
running app. Run it after model or policy changes.

## Confidence calibration (IF-SYS-111, ACC-M16)

Until a calibration is active, every answer's confidence is "uncalibrated" and capped at
`medium`. There are three ways to get a calibrated band (high / medium / low):

1. **Fit your own (recommended).** Add at least 30 private cases with at least 10 wrong
   answers per route, then:
   `insightflow eval private --config insightflow.yaml --fit-calibration cal.json`.
   The cases run with calibration off, so the scores are raw. The file is written with mode
   0600 only if a route had enough support. Install it with
   `insightflow calibration install cal.json --config insightflow.yaml --tenant T --user U
   --role governance`. The install is audited.
2. **Use the shipped fit.** Set `confidence: {builtin_calibration: true}`. It was fitted on
   the golden corpus (synthetic pack data), not on your data. Reasons say
   "golden corpus (builtin)".
3. **Corpus replay.** `insightflow corpus replay --refit` (see Alerts) fits and installs a
   new calibration when ECE drifts.

An installed calibration always wins over the shipped one. A raw score lower than any score
the fit saw stays uncalibrated. A raw score between two scores the fit saw takes the lower
one's probability, so a penalty the fit never saw (for example an agentic plan on an
uncertified metric) is not rounded up to the clean answers' band. Files fitted before M29
lack the per-block `starts` and keep rounding up; refit to get the conservative behaviour.
Cached answers are keyed by the calibration version, so installing one never serves an old
band.

"High" means at least 97% historical precision for similar answers (XI.3), so it needs
evidence: the calibration block the score falls in must have a 95% lower bound of at least
97% precision. An all-correct block needs about 125 answers. A thinner block is capped at
medium, with the reason "capped at medium: high precision was seen on only N similar
answers". The shown probability is floored to 3 decimals and never exceeds 0.999.

Agentic answers start from a raw score of 0.8 and are lowered when a check finds a problem:
a breakdown whose parts do not add up to the measured change (×0.6), members hidden by
small-cell suppression (×0.8), a forecast whose backtest error is above 50% MAPE (×0.85),
truncated results, removed sentences, assumptions, an uncertified or partial plan. The
reasons list every factor that applied.

A metric the question did not name exactly lowers the score, with the reason "the metric was
inferred, not named exactly (see assumptions)": ×0.9 for a word several metrics share that
the asker's role resolved ("'stock' read as Stock value (default for your role)"), for a
spelling correction and for ignored words; ×0.95 for a follow-up that inherits the metric.

## Conversation state (IF-SYS-031)

Follow-ups ("and last month?", "compare it with last year", "why?") use the last answered plan
of a conversation. With `privacy.persist_conversations: true` (the default) it is kept in the
local metadata store, so follow-ups survive restarts and work across sidecar workers that share
`catalog.db`; with `false` it stays in memory.

- **What is kept:** the plan only (metrics, breakdowns, filters, period), never question text or
  results. A plan can contain filter values such as an outlet name.
- **Who can resume it:** the same tenant and user, under the same policy and semantic-model
  version; anything else starts afresh.
- **Limits:** `conversations: {ttl_minutes: 30, max_per_user: 50, max_total: 10000}`.
- **Cleanup:** schedule `insightflow run-job purge-conversations --config insightflow.yaml`
  (e.g. hourly). A user's own state is deleted with `client.forget_conversations(ctx)`.

## Source outages and slow queries

- **Server down or restarting:** asks return `status: failed` with "The data source could not
  answer this query.", and `insightflow_source_errors_total{code="IF-SOURCE-UNAVAILABLE"}`
  rises. When the server is back, the next ask reconnects by itself, with no restart.
- **Stuck or slow query** (locks, a heavy scan): `runtime.max_query_seconds` (default 30)
  ends it at the server, and the ask returns "The query did not finish in time."

## Document index refresh (ZC-OPS-07)

```sh
insightflow documents refresh ./docs --config insightflow.yaml --user gov --role governance \
    --max-cpu-percent 25
```

Unchanged files are skipped by content hash. Before each file the refresh waits until no
query has run for `retrieval.refresh.idle_after_s`, but never longer than `max_idle_wait_s`
in total. It then sleeps as needed to stay under `max_cpu_percent` of one core. The waits,
the throttling and the measured CPU share are printed and audited (`documents.refresh`).
Schedule it from cron next to `run-job`.

## Exports and differencing (SEC2-10, SEC2-06)

- **Exports need their own grant:** `{roles: [...], can_export: true, max_export_rows: 5000}`
  in the policy file. Viewing an answer never implies exporting it.
- **What an export does:** `GET /answers/<request_id>/export?format=csv|json` (browser
  routes and the sidecar) or `client.export()` re-runs the answer under the policy in force
  now and caps the rows.
- **Watermark:** every file carries the user, tenant and export id.
- **Audit:** each export is audited with the SHA-256 of its data. To trace a leaked file,
  match its hash or its `insightflow_export` id against the `export` events in the audit
  log.
- **Differencing:** publishing a metric as a company aggregate
  (`visibility: company_aggregate_allowed`) lets scoped users see the company total. If
  their own total is also visible, the difference reveals everyone else. InsightFlow alerts
  when that "everyone else" is smaller than `privacy.min_group_size`.
- **Multi-process deployments:** run
  `insightflow security differencing --config insightflow.yaml --since <ISO time>` daily;
  it exits 2 on findings.
- **Security report:** `make security-report` re-runs the tests behind every Part XV control
  and writes `docs/eval/security-report.md`.

## Dashboards, peer benchmarks and warm-up (DB-01..03, OH-05, IF-SYS-112-V04)

- **Tiles hold plans, not numbers.** `POST /answers/<id>/pin`, `client.pin()` or
  `insightflow dashboard ...` save a tile. Every view re-runs each tile as the viewer, so
  sharing a dashboard with a role (`shared_roles`) shows each person only their own scope.
  Dashboard views are audited as `execute` events.
- **"My area":** `insightflow dashboard persona --user ...` builds tiles from the persona KPI
  set. Override the set in config:
  `personas.kpi_sets: {manager: [net_sales, discount_pct]}`.
- **Digests of a dashboard:** add `dashboard: <id>` to a digest. Each recipient gets static
  HTML of the tiles they may see. Recipients who cannot open the dashboard get nothing.
- **Peer benchmarks:** publish a metric with `peer_benchmark: anonymized` in the semantic
  model. Users then see their own stores' rank buckets and the peer median and quartiles,
  never other stores. At least `max(5, privacy.min_group_size)` peers are required.
- **Warm-up:** list principals under `cache.warmup.principals` and schedule
  `insightflow run-job warm-cache` before working hours. It runs in idle windows under
  `cache.warmup.max_cpu_percent`, and dashboards then open from the cache.

## Support bundle (ZC-OPS-08)

```sh
insightflow bugreport --config insightflow.yaml --out bugreport.zip
```

The bundle holds versions, the redacted config (DSNs reduced to their reference or a masked
URL), store health with row counts only, audit-chain status and cache health. It never holds
data, questions, answers, SQL, tenant or user ids, or your home path. Read `README.txt` inside
the bundle, then attach it to an issue yourself; nothing is uploaded.

## Releases (maintainers)

`make release-dry-run` writes `dist/release/`:
- the wheel and sdist, built twice and checked byte-identical;
- `sbom.cdx.json` (CycloneDX 1.5);
- both licence reports and the zero-cost attestation;
- `release.json` and `SHA256SUMS`.

It also installs the wheel into a clean venv offline. Signing and publishing are separate
maintainer steps.
