"""Structured, redacting logging (v1 §5 "Redact credentials...", R14 observability).

InsightFlow never configures the host's root logger. Library modules obtain loggers through
:func:`get_logger`, which attaches :class:`RedactingFilter` to each logger, so records are
redacted before *any* handler (host or ours) sees them. :func:`configure_logging` is an
optional helper for CLI/sidecar use that installs a JSON formatter on the ``insightflow``
logger only.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

_SENSITIVE_KEY = re.compile(
    r"(^|_)(password|passwd|pwd|secret|token|api_?key|access_?key|credentials?|dsn|"
    r"authorization|cookie)$",
    re.IGNORECASE,
)
_URL_CREDENTIALS = re.compile(
    r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)(?P<user>[^:/@\s]+):[^@/\s]+@"
)
_KEY_VALUE = re.compile(
    r"(?P<key>\b(?:password|passwd|pwd|secret|token|api_?key|access_?key)\b\s*[=:]\s*)"
    r"(?P<q>['\"]?)[^\s'\";,&]+(?P=q)",
    re.IGNORECASE,
)
REDACTED = "***"

_STD_ATTRS = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message"}


def redact_text(text: str) -> str:
    text = _URL_CREDENTIALS.sub(lambda m: f"{m['scheme']}{m['user']}:{REDACTED}@", text)
    return _KEY_VALUE.sub(lambda m: f"{m['key']}{m['q']}{REDACTED}{m['q']}", text)


def redact_value(key: str, value: Any) -> Any:
    if _SENSITIVE_KEY.search(key):
        return REDACTED
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {str(k): redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact_value(key, v) for v in value]
    return value


class RedactingFilter(logging.Filter):
    """Redacts the formatted message and every ``extra`` field in place."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # malformed %-args: keep the raw template
            message = str(record.msg)
        record.msg = redact_text(message)
        record.args = None
        for key in list(record.__dict__):
            if key not in _STD_ATTRS:
                record.__dict__[key] = redact_value(key, record.__dict__[key])
        return True


_FILTER = RedactingFilter()


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)
    if _FILTER not in logger.filters:
        logger.addFilter(_FILTER)
    return logger


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        body: dict[str, Any] = {
            "ts": round(record.created, 3),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in _STD_ATTRS:
                body[key] = value
        if record.exc_info and record.exc_info[0] is not None:
            body["exc_type"] = record.exc_info[0].__name__
        return json.dumps(body, default=str, sort_keys=True)


def configure_logging(fmt: str = "json", level: int = logging.INFO) -> logging.Handler:
    """Install a handler on the ``insightflow`` logger (CLI / sidecar). Returns it."""
    logger = get_logger("insightflow")
    handler = logging.StreamHandler()
    handler.addFilter(_FILTER)
    handler.setFormatter(
        JsonFormatter()
        if fmt == "json"
        else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    logger.addHandler(handler)
    logger.setLevel(level)
    return handler


@contextmanager
def operation(logger: logging.Logger, event: str, **fields: Any) -> Iterator[dict[str, Any]]:
    """Emit ``<event>.start`` / ``.finish`` / ``.failure`` with duration (v1 R14).

    The yielded dict can be filled with outcome fields that are added to the finish event.
    """
    start = time.monotonic()
    outcome: dict[str, Any] = {}
    logger.debug("%s.start", event, extra={"event": f"{event}.start", **fields})
    try:
        yield outcome
    except Exception as exc:
        logger.warning(
            "%s.failure",
            event,
            extra={
                "event": f"{event}.failure",
                "duration_ms": _ms(start),
                "error_code": getattr(exc, "code", type(exc).__name__),
                **fields,
            },
        )
        raise
    logger.info(
        "%s.finish",
        event,
        extra={"event": f"{event}.finish", "duration_ms": _ms(start), **fields, **outcome},
    )


def _ms(start: float) -> float:
    return round((time.monotonic() - start) * 1000, 3)
