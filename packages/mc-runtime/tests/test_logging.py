from __future__ import annotations

import json
import logging

from mc_runtime.logging import JsonFormatter, request_id_var


def _record(message: str, **extra: object) -> logging.LogRecord:
    record = logging.LogRecord("t", logging.INFO, __file__, 1, message, None, None)
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_formats_one_json_object_with_extras() -> None:
    line = JsonFormatter("api").format(_record("hello", series_id="fred.DGS10"))
    payload = json.loads(line)
    assert payload["service"] == "api"
    assert payload["level"] == "INFO"
    assert payload["message"] == "hello"
    assert payload["series_id"] == "fred.DGS10"
    assert "\n" not in line


def test_includes_request_id_when_set() -> None:
    token = request_id_var.set("abc123")
    try:
        payload = json.loads(JsonFormatter("api").format(_record("x")))
    finally:
        request_id_var.reset(token)
    assert payload["request_id"] == "abc123"


def test_includes_exception_text() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())
    payload = json.loads(JsonFormatter("api").format(record))
    assert "ValueError: boom" in payload["exception"]


def test_extra_fields_cannot_overwrite_core_fields() -> None:
    payload = json.loads(JsonFormatter("api").format(_record("x", level="ok", service="other")))
    assert payload["level"] == "INFO"
    assert payload["service"] == "api"
