"""Persona resolution (Part X, IF-SYS-108-V01/V04, P-00..P-02).

Personas shape defaults (scope, time window, depth, narrative); they never grant access
(P-00). They are derived from host roles through a configured mapping, never from question
text (P-01).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from insightflow.context.user_context import UserContext
from insightflow.errors import AuthError

Persona = Literal["frontline", "team_lead", "manager", "vp", "founder", "finance", "analyst"]

PERSONAS: tuple[Persona, ...] = (
    "frontline",
    "team_lead",
    "manager",
    "vp",
    "founder",
    "finance",
    "analyst",
)

#: Narrowest scope first (P-02). X.2 gives scope defaults: own counter < own team < own region
#: < legal entity / granted datasets < business unit < company. Documented in ADR-002.
SCOPE_RANK: Mapping[Persona, int] = {
    "frontline": 0,
    "team_lead": 1,
    "manager": 2,
    "analyst": 3,
    "finance": 4,
    "vp": 5,
    "founder": 6,
}

DEFAULT_PERSONA: Persona = "frontline"


@dataclass(frozen=True, slots=True)
class PersonaResolution:
    persona: Persona
    granted: tuple[Persona, ...]
    source: Literal["requested", "narrowest_granted", "unknown_role_default"]


def resolve_persona(ctx: UserContext, role_map: Mapping[str, Persona]) -> PersonaResolution:
    """Resolve the persona for ``ctx``.

    * roles map to personas through ``role_map``; roles not in the map grant nothing;
    * no mapped role -> ``frontline`` (narrowest scope, IF-SYS-108-V01);
    * a requested persona must be granted, otherwise the request is denied (IF-SYS-108-V04);
    * otherwise the narrowest granted persona is used (P-02).
    """
    granted = tuple(
        sorted({role_map[r] for r in ctx.roles if r in role_map}, key=lambda p: SCOPE_RANK[p])
    )
    if ctx.persona is not None:
        if ctx.persona not in granted:
            raise AuthError(
                f"persona {ctx.persona!r} is not granted to this principal",
                code="IF-AUTH-PERSONA-NOT-GRANTED",
            )
        persona: Persona = next(p for p in granted if p == ctx.persona)
        return PersonaResolution(persona, granted, "requested")
    if not granted:
        return PersonaResolution(DEFAULT_PERSONA, (DEFAULT_PERSONA,), "unknown_role_default")
    return PersonaResolution(granted[0], granted, "narrowest_granted")
