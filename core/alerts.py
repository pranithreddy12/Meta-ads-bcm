"""Email the operator. Never raises: a broken mail server must not stop a pause.

python -m core.alerts     sends a test alert, to check real delivery"""

import logging
import os

from core import email

log = logging.getLogger(__name__)


def check_mail() -> None:
    """For the watchdog, which starts either way: ads nobody is watching are worse than
    warnings nobody gets."""
    try:
        email.require_real_mail()
    except RuntimeError as error:
        log.error("%s", error)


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


if __name__ == "__main__":
    import asyncio
    import sys

    from core import redact

    redact.install()
    sys.exit(0 if asyncio.run(operator("Test alert", "If you can read this, alerts work.")) else 1)
