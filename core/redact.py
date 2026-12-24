"""The one place secrets are removed: from log records here, from everything written to the
database (core/db.py) and from API replies (apps/api/main.py)."""

import logging
import re
import traceback
from typing import Any

PATTERNS = [
    re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+"),  # JWT
    re.compile(r"EAA[A-Za-z0-9]{20,}"),  # Meta access token
    re.compile(r"(?i)\b(bearer)\s+[\w.~+/=-]+"),
    re.compile(
        r"(?i)((?:access_token|verify_token|client_secret|appsecret_proof|password|api_key|secret)"
        r"[\"']?\s*[=:]\s*[\"']?)[^\s\"'&,}]+"
    ),
    re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"),  # credentials in a URL
]


def redact(message: str) -> str:
    for pattern in PATTERNS:
        keep = ""
        if pattern.groups:  # "bearer x" keeps its space; "key=x" already has its separator
            keep = r"\1 " if "bearer" in pattern.pattern else r"\1"
        message = pattern.sub(keep + "[REDACTED]", message)
    return message


def install() -> None:
    previous = logging.getLogRecordFactory()

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        # Arguments are scrubbed one by one first: uvicorn's access formatter needs them.
        if isinstance(record.args, tuple):
            record.args = tuple(redact(a) if isinstance(a, str) else a for a in record.args)
        message = record.getMessage()
        if redact(message) != message:  # a secret split between message and arguments
            record.msg, record.args = redact(message), ()
        if record.exc_info and record.exc_info[0]:
            record.exc_text = redact("".join(traceback.format_exception(*record.exc_info)))
            record.exc_info = None
        return record

    logging.setLogRecordFactory(factory)
