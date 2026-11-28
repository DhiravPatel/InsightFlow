"""Child process for the crash tests (M20 fault injection). Killed with SIGKILL mid-flight.

``ask <config> <now-iso> <tenant> <user> <roles> <tz>``: four threads ask questions and rate
each answer; every request id is printed (and flushed) only after ``ask`` and
``record_feedback`` have both returned, so the parent knows which writes were acknowledged.

``migrate <store> <rows>``: applies the built-in migrations plus a deliberately slow one;
prints ``migrating`` just before it starts.
"""

from __future__ import annotations

import sys
import threading
from datetime import datetime

QUESTIONS = [
    "net sales last month",
    "net sales by outlet last month",
    "orders by channel last month",
    "top 3 items by net sales last month",
    "covers last month",
    "aov by outlet last month",
]


def ask(config: str, now_iso: str, tenant: str, user: str, roles: str, tz: str) -> None:
    from insightflow import InsightFlow, UserContext

    client = InsightFlow.from_config(config).open()
    ctx = UserContext(tenant_id=tenant, user_id=user, roles=tuple(roles.split(",")), timezone=tz)
    now = datetime.fromisoformat(now_iso)
    out = threading.Lock()

    def worker(k: int) -> None:
        i = k
        while True:
            q = QUESTIONS[i % len(QUESTIONS)]
            r = client.ask(q, ctx, now=now)
            client.record_feedback(ctx, r.request_id, "up" if i % 2 else "down", reason="other")
            with out:
                sys.stdout.write(f"{r.request_id} {r.status}\n")
                sys.stdout.flush()
            i += 1

    for k in range(4):
        threading.Thread(target=worker, args=(k,), daemon=True).start()
    threading.Event().wait()  # until killed


def migrate(store_path: str, rows: str) -> None:
    from insightflow.catalog.store import MetadataStore, Migration, builtin_migrations

    slow = Migration(
        9999,
        "9999_fault_slow",
        "CREATE TABLE fault_slow AS WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL "
        f"SELECT x + 1 FROM r WHERE x < {int(rows)}) SELECT x, hex(randomblob(16)) AS pad FROM r;",
    )
    sys.stdout.write("migrating\n")
    sys.stdout.flush()
    MetadataStore(store_path, migrations=(*builtin_migrations(), slow)).open()
    sys.stdout.write("done\n")
    sys.stdout.flush()


if __name__ == "__main__":
    {"ask": ask, "migrate": migrate}[sys.argv[1]](*sys.argv[2:])
