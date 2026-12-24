"""Email behind an adapter. Nothing leaves the machine unless EMAIL_MODE=smtp."""

import asyncio
import hashlib
import hmac
import logging
import os
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr
from typing import Protocol
from uuid import UUID

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Email:
    to: str
    sender_name: str
    reply_to: str
    subject: str
    body: str
    unsubscribe_url: str


class Mailer(Protocol):
    status: str  # what a message becomes after send()

    async def send(self, email: Email) -> None: ...


class ConsoleMailer:
    status = "simulated"

    async def send(self, email: Email) -> None:
        log.info("email not sent (EMAIL_MODE is not smtp): %s", email.subject)


def compose(email: Email, from_address: str) -> EmailMessage:
    message = EmailMessage()
    message["From"] = formataddr((email.sender_name, from_address))
    message["To"] = email.to
    message["Reply-To"] = email.reply_to
    message["Subject"] = email.subject
    footer = f"\n\n--\n{email.sender_name}\nReply to this email to reach us.\n"
    if email.unsubscribe_url:  # empty only on alerts to the operator
        message["List-Unsubscribe"] = f"<{email.unsubscribe_url}>"
        message["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
        footer += f"Unsubscribe: {email.unsubscribe_url}\n"
    message.set_content(email.body + footer)
    return message


class SmtpMailer:
    status = "sent"

    def _send(self, email: Email) -> None:
        env = os.environ
        with smtplib.SMTP(env["SMTP_HOST"], int(env.get("SMTP_PORT", "587")), timeout=20) as smtp:
            # The default context does not check certificates; this one does, before the login.
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(env["SMTP_USER"], env["SMTP_PASSWORD"])
            smtp.send_message(compose(email, env["EMAIL_FROM"]))

    async def send(self, email: Email) -> None:
        await asyncio.to_thread(self._send, email)


def mailer_from_env() -> Mailer:
    return SmtpMailer() if os.environ.get("EMAIL_MODE") == "smtp" else ConsoleMailer()


def unsubscribe_signature(tenant_id: UUID, contact_id: UUID) -> str:
    secret = os.environ["UNSUBSCRIBE_SECRET"].encode()
    return hmac.new(secret, f"{tenant_id}|{contact_id}".encode(), hashlib.sha256).hexdigest()


def unsubscribe_url(tenant_id: UUID, contact_id: UUID) -> str:
    base = os.environ["PUBLIC_URL"].rstrip("/")
    return f"{base}/u/{tenant_id}/{contact_id}/{unsubscribe_signature(tenant_id, contact_id)}"
