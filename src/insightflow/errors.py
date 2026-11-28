"""Typed InsightFlow errors.

Every error carries a stable machine-readable ``code`` (``IF-<AREA>-<NAME>``) so hosts, the
eval harness and repair loops react to codes rather than to message text (v1 R12, ACC-M07).

``detail`` is safe to show to an end user. ``internal`` may hold diagnostic text (for example
a raw database message) that is only ever written to redacted logs, never returned to a model
or a user.
"""

from __future__ import annotations


class InsightFlowError(Exception):
    """Base class for all InsightFlow errors."""

    code: str = "IF-INTERNAL"
    retryable: bool = False

    def __init__(self, message: str, *, code: str | None = None, internal: str | None = None):
        if code is not None:
            self.code = code
        super().__init__(f"{self.code}: {message}")
        self.detail = message
        self.internal = internal


class ConfigError(InsightFlowError):
    """The configuration file is missing, unreadable or fails schema validation."""

    code = "IF-CFG-INVALID"


class AuthError(InsightFlowError):
    """Trusted identity is missing, malformed, expired or asks for an ungranted persona."""

    code = "IF-AUTH-DENIED"


class RuntimeStateError(InsightFlowError):
    """The client is used outside its lifecycle (not opened, or already closed)."""

    code = "IF-RUNTIME-STATE"


class ConnectorError(InsightFlowError):
    """A connector could not be created, opened or used."""

    code = "IF-CONN-FAILED"


class ExecutionError(InsightFlowError):
    """A query failed at the source. ``code`` distinguishes timeout, cancel, schema, etc."""

    code = "IF-EXEC-FAILED"


class CatalogError(InsightFlowError):
    """Schema discovery or the metadata store failed."""

    code = "IF-CATALOG-FAILED"


class StoreError(InsightFlowError):
    """The local metadata store is corrupt, locked or has an incompatible migration."""

    code = "IF-STORE-FAILED"


class SemanticModelError(InsightFlowError):
    """The semantic model failed validation or lint."""

    code = "IF-SEM-INVALID"

    def __init__(self, message: str, *, issues: tuple[str, ...] = (), code: str | None = None):
        super().__init__(message, code=code)
        self.issues = issues


class IRValidationError(InsightFlowError):
    """An IR document is malformed or violates an IR invariant (IR-V2-01..04)."""

    code = "IF-IR-INVALID"


class CompileError(InsightFlowError):
    """IR could not be compiled to SQL (unknown id, no join path, fan-out, unit mismatch...)."""

    code = "IF-COMPILE-FAILED"


class SafetyError(InsightFlowError):
    """The SQL safety gateway rejected a statement."""

    code = "IF-SAFETY-REJECTED"


class RequestError(InsightFlowError):
    """A request argument is malformed or out of bounds (prefix too long, unknown rating)."""

    code = "IF-REQUEST-INVALID"
