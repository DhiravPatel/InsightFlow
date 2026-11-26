"""Redacting structured logs (v1 §5 redaction, R14 observability)."""

from __future__ import annotations

import io
import json
import logging

import pytest

from insightflow.obs.logging import JsonFormatter, get_logger, operation, redact_text


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        ("connecting to postgresql://app:Sup3rS3cret@db:5432/pos", "Sup3rS3cret"),
        ("mysql://reader:pa%40ss@10.0.0.1/db", "pa%40ss"),
        ("password=hunter2 user=bob", "hunter2"),
        ("api_key: 'sk-live-abcdef'", "sk-live-abcdef"),
        ('token="tok_123"', "tok_123"),
    ],
)
def test_redact_text(raw: str, secret: str) -> None:
    out = redact_text(raw)
    assert secret not in out
    assert "***" in out


def _capture(name: str) -> tuple[logging.Logger, io.StringIO]:
    logger = get_logger(name)
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(JsonFormatter())
    logger.handlers = [handler]
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    return logger, buf


def test_logger_redacts_message_args_and_extras() -> None:
    logger, buf = _capture("insightflow.test.redact")
    logger.info("dsn %s", "postgresql://u:pw123@h/db",
                extra={"dsn": "postgresql://u:pw123@h/db", "rows": 5, "note": "secret=abc"})  # fmt: skip
    record = json.loads(buf.getvalue())
    text = buf.getvalue()
    assert "pw123" not in text
    assert "abc" not in text
    assert record["rows"] == 5
    assert record["dsn"] == "***"


def test_operation_emits_finish_and_failure_events() -> None:
    logger, buf = _capture("insightflow.test.op")
    with operation(logger, "unit.work", source_id="pos") as out:
        out["tables"] = 3
    with pytest.raises(ValueError, match="nope"), operation(logger, "unit.fail"):
        raise ValueError("nope")
    events = [json.loads(line) for line in buf.getvalue().splitlines()]
    kinds = [e["event"] for e in events]
    assert kinds == ["unit.work.start", "unit.work.finish", "unit.fail.start", "unit.fail.failure"]
    assert events[1]["tables"] == 3 and events[1]["duration_ms"] >= 0
    assert events[3]["error_code"] == "ValueError"
