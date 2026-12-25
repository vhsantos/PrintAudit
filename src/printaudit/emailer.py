"""SMTP helper for PrintAudit report delivery."""

from __future__ import annotations

import mimetypes
import smtplib
import ssl
from collections.abc import Sequence
from email.message import EmailMessage
from pathlib import Path

from .config import EmailSettings, resolve_smtp_password

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

# In-memory attachment: (file name, content)
Attachment = tuple[str, bytes]


class EmailDeliveryError(RuntimeError):
    """Raised when sending email reports fails."""


def check_login_allowed(settings: EmailSettings) -> None:
    host = settings.smtp_host or "localhost"
    wants_login = bool(settings.smtp_user or settings.smtp_password)
    encrypted = settings.use_ssl or settings.use_tls
    if wants_login and not encrypted and host not in LOCAL_HOSTS:
        raise EmailDeliveryError(
            f"Refusing to send SMTP credentials to {host} without "
            "encryption; set use_tls=true or use_ssl=true."
        )


class EmailClient:
    """Thin SMTP wrapper using :class:`EmailSettings`."""

    def __init__(self, settings: EmailSettings):
        self.settings = settings

    def send_report(
        self,
        subject: str,
        body: str,
        attachments: Sequence[Path | Attachment] | None = None,
        html_body: str | None = None,
    ) -> None:
        """Send the report; ``html_body`` adds an HTML part to the text."""

        if not self.settings.enabled:
            raise EmailDeliveryError(
                "Email delivery disabled in configuration."
            )
        if not self.settings.recipients:
            raise EmailDeliveryError(
                "Email enabled but no recipients configured."
            )
        # Also covers callers that skip run_report and its early check
        resolve_smtp_password(self.settings)

        message = EmailMessage()
        message["Subject"] = subject
        from_addr = (
            self.settings.from_address
            or self.settings.smtp_user
            or "printaudit@localhost"
        )
        message["From"] = from_addr
        message["To"] = ", ".join(self.settings.recipients)
        message.set_content(body)
        if html_body:
            # Mail clients without HTML support show the text part
            message.add_alternative(html_body, subtype="html")

        for item in attachments or []:
            if isinstance(item, Path):
                name, data = item.name, item.read_bytes()
            else:
                name, data = item
            mime, _ = mimetypes.guess_type(name)
            maintype, subtype = (mime or "application/octet-stream").split("/")
            # Our text files are UTF-8; without it readers assume ASCII
            params = {"charset": "utf-8"} if maintype == "text" else {}
            message.add_attachment(
                data,
                maintype=maintype,
                subtype=subtype,
                filename=name,
                params=params,
            )

        self._send(message)

    def _send(self, message: EmailMessage) -> None:
        settings = self.settings
        check_login_allowed(settings)
        host = settings.smtp_host or "localhost"
        wants_login = bool(settings.smtp_user or settings.smtp_password)

        # Verifies the server certificate and hostname
        context = ssl.create_default_context()
        try:
            server: smtplib.SMTP
            if settings.use_ssl:
                server = smtplib.SMTP_SSL(
                    host, settings.smtp_port, timeout=30, context=context
                )
            else:
                server = smtplib.SMTP(host, settings.smtp_port, timeout=30)
            with server:
                if settings.use_tls and not settings.use_ssl:
                    server.starttls(context=context)
                if wants_login:
                    server.login(settings.smtp_user, settings.smtp_password)
                refused = server.send_message(message)
        except OSError as exc:  # SMTPException and SSLError included
            raise EmailDeliveryError(str(exc)) from exc
        # Partly refused recipients don't raise, so check explicitly
        if refused:
            raise EmailDeliveryError(
                "Report sent, but these recipients were refused: "
                + ", ".join(sorted(refused))
            )
