"""Email the operator. Never raises: a broken mail server must not stop a pause."""

import logging
import os

from core import email

log = logging.getLogger(__name__)


async def operator(subject: str, body: str) -> bool:
    """True only if a mail server took it."""
    log.error("ALERT %s: %s", subject, body)
    to = os.environ.get("OPERATOR_EMAIL")
    if not to:
        log.error("OPERATOR_EMAIL is not set: the alert was not emailed")
        return False
    try:
        sender = email.mailer_from_env()
        await sender.send(email.Email(to, "Autopilot alerts", to, subject, body, ""))
        return sender.status == "sent"
    except Exception:
        log.exception("the alert email failed")
        return False
