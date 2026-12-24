"""Scrubs token-shaped strings from every log record, including tracebacks."""

import logging
import re
import traceback
from typing import Any

PATTERNS = [
    re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+"),  # JWT
    re.compile(r"EAA[A-Za-z0-9]{20,}"),  # Meta access token
    re.compile(r"(?i)\b(bearer)\s+[\w.~+/=-]+"),
    re.compile(
        r"(?i)((?:access_token|client_secret|appsecret_proof|password|api_key|secret)"
        r"[\"']?\s*[=:]\s*[\"']?)[^\s\"'&,}]+"
    ),
    re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"),  # credentials in a URL
]


def redact(message: str) -> str:
    for pattern in PATTERNS:
        keep = r"\1 " if pattern.groups else ""
        message = pattern.sub(keep + "[REDACTED]", message)
    return message


def install() -> None:
    previous = logging.getLogRecordFactory()

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        record.msg, record.args = redact(record.getMessage()), ()
        if record.exc_info and record.exc_info[0]:
            record.exc_text = redact("".join(traceback.format_exception(*record.exc_info)))
            record.exc_info = None
        return record

    logging.setLogRecordFactory(factory)
