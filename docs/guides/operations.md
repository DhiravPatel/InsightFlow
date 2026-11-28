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

Suggested alerts, using rules in the host's existing scraper:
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

## Source outages and slow queries

- **Server down or restarting:** asks return `status: failed` with "The data source could not
  answer this query.", and `insightflow_source_errors_total{code="IF-SOURCE-UNAVAILABLE"}`
  rises. When the server is back, the next ask reconnects by itself, with no restart.
- **Stuck or slow query** (locks, a heavy scan): `runtime.max_query_seconds` (default 30)
  ends it at the server, and the ask returns "The query did not finish in time."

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
