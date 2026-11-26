"""Policy + org hierarchy fixture for the RST data (Part X shapes)."""

from __future__ import annotations

from typing import Any

import yaml

from tests.fixtures.rst import OUTLETS


def policy_doc() -> dict[str, Any]:
    units: list[dict[str, Any]] = [
        {"id": "acme", "type": "company", "name": "Acme Foods"},
        {"id": "south", "parent": "acme", "type": "region", "name": "South"},
        {"id": "west", "parent": "acme", "type": "region", "name": "West"},
    ]
    for oid, name, city in OUTLETS:
        units.append({"id": f"store_{oid}", "parent": "south" if city == "Bengaluru" else "west",
                      "type": "store", "name": name, "keys": {"outlet": [oid]}})  # fmt: skip
    return {
        "policy": {
            "version": 1,
            "grants": [
                {"roles": ["area_manager", "store_manager"], "metrics": ["*"], "dimensions": ["*"],
                 "exclude_dimensions": ["customer_name"]},
                {"roles": ["ceo"], "metrics": ["*"], "dimensions": ["*"], "row_scope": "all",
                 "can_view_sql": True},
                {"roles": ["cashier"], "metrics": ["orders"], "dimensions": ["channel", "daypart"]},
                {"roles": ["governance"], "metrics": ["*"], "dimensions": ["*"], "row_scope": "all"},
            ],
            "org": {
                "unit_types": ["company", "region", "store"],
                "scoping_roles": ["manager"],
                "bindings": [{"unit_type": "store", "dimension": "outlet"}],
                "units": units,
                "memberships": [
                    {"user": "south.mgr", "unit": "south", "role": "manager"},
                    {"user": "powai.mgr", "unit": "store_4", "role": "member"},
                    {"user": "cashier.1", "unit": "store_1", "role": "member"},
                    {"user": "expired.mgr", "unit": "south", "role": "manager",
                     "valid_until": "2026-01-01T00:00:00+00:00"},
                ],
            },
        }
    }  # fmt: skip


def policy_yaml() -> str:
    return yaml.safe_dump(policy_doc(), sort_keys=False)


ROLE_MAP = {"store_manager": "team_lead", "area_manager": "manager", "ceo": "founder",
            "cashier": "frontline", "analyst": "analyst", "governance": "analyst"}  # fmt: skip
