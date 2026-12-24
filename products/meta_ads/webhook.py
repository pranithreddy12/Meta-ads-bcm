"""Meta leadgen webhook. Payload shape and X-Hub-Signature-256 from Meta's webhooks docs, read
2026-12-24. The docs say "SHA256 signature using the payload and your app's App Secret"; we use
HMAC-SHA256, to be confirmed with the first real test lead."""

import hashlib
import hmac
import json
from typing import Any

from sqlalchemy import text

from core.db import Sessions


def valid_signature(secret: str, body: bytes, header: str) -> bool:
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header.encode())


def lead_changes(body: bytes) -> list[dict[str, str]]:
    """Every leadgen change in a batch. Anything malformed is skipped."""
    found: list[dict[str, str]] = []
    try:
        payload: Any = json.loads(body)
        for entry in payload["entry"]:
            for change in entry["changes"]:
                value = change.get("value", {})
                if change.get("field") == "leadgen" and value.get("leadgen_id"):
                    found.append(
                        {"lead_id": str(value["leadgen_id"]), "page_id": str(value["page_id"])}
                    )
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return found


async def accept(app: Sessions, body: bytes) -> int:
    """Store and return fast; the worker does the fetching. Redeliveries are dropped here."""
    changes = lead_changes(body)
    async with app() as session, session.begin():
        for change in changes:
            await session.execute(
                text(
                    "INSERT INTO webhook_events (provider, event_key, payload) "
                    "VALUES ('meta', :k, CAST(:p AS jsonb)) "
                    "ON CONFLICT (provider, event_key) DO NOTHING"
                ),
                {"k": change["lead_id"], "p": json.dumps(change)},
            )
    return len(changes)
