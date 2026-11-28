# T1–T4 smoke tests, host profile S budget

Measured by `scripts/smoke_topologies.py` on 2026-11-28 (Darwin arm64, 10 CPUs, Python 3.13.11).
CPU limit: not enforced on Darwin (no CPU affinity tool); host has 10 CPUs. Memory is measured (peak RSS via `wait4`), not capped.
Profile S budget: peak RSS ≤ 1 GB per process and warm L1–L4 p95 ≤ 1.5 s. The source is
in-process SQLite, so DB time is inside the 1.5 s. Answer cache off; models off (Tier 0).
Seeded RST pack (tiny), 10 questions × 3 principals for T1/T2, 10 for T3.

**This host is not profile-S hardware.** These numbers show the topologies work within
the budget here; they are not a substitute for running this script on a real 2 vCPU / 1 GB host.

| Topology | Result | Peak RSS (MB) | Cold ask (s) | p50 (s) | p95 (s) | Max (s) | Notes |
|---|---|---:|---:|---:|---:|---:|---|
| T1 embedded | pass | 70.3 | 0.35 | 0.038 | 0.059 | 0.062 | open 0.037 s; answered: 30 |
| T2 sidecar | pass | 80.5 | 0.543 | 0.067 | 0.102 | 0.125 | answered: 30 |
| T3 studio | pass | 80.3 | 0.077 | 0.063 | 0.086 | 0.086 | answered: 10 |
| T4 run-job | pass | 71.0 | – | – | – | – | wall 3.144 s, delivered 3 digests |

Overall: **pass**.
