"""The coach's e-mails, read only from the authorised senders (never the whole mailbox).

- The mailbox is opened read-only (``EXAMINE``) and searched server-side with
  ``FROM <sender> SINCE <date> SMALLER <max_bytes>`` (several senders: ``OR FROM ... FROM
  ...``): other messages are never downloaded.
- A message is kept only when its ``From`` is exactly one of the senders AND the user's own
  receiving server authenticated it (``authenticated``: its DMARC, or aligned DKIM, verdict).
- ``.docx`` attachments are read as text (python-docx), tables row by row, empty cells kept so
  that a column stays a day. Message contents are never logged.
- With a ``cutoff`` (``COACHBOX_SINCE``), a message whose ``Date`` header is earlier is dropped
  before anything else. The cut is made on that header because IMAP ``SINCE`` only compares
  days (RFC 3501: time and timezone ignored); the server search is unchanged. A message without
  ``Date`` is kept (its day is today).
"""

import hashlib
import imaplib
import io
import logging
import re
import ssl
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default as default_policy
from email.utils import parseaddr

from docx import Document
from docx.table import Table

logger = logging.getLogger(__name__)
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(frozen=True, slots=True)
class Mail:
    id: str
    """Message-ID (without its angle brackets), else a digest of the message."""
    sent: date
    """Day of its ``Date`` header in Tempo's timezone: the reference of relative days
    (« demain », « mercredi »)."""
    text: str
    """Subject, body and the text of its ``.docx`` attachments."""
    subject: str
    """Its subject: how the user recognises it in a notification."""


def authenticated(message: EmailMessage, sender: str, trusted_authserv_id: str) -> bool:
    """True when the user's OWN receiving server recorded, for the sender's domain, DMARC pass
    (``header.from`` aligned) or DKIM pass (``header.d`` / ``header.i``).

    Only the topmost ``Authentication-Results`` header carrying ``trusted_authserv_id`` counts
    (RFC 8601: the receiving server adds it last and removes forged copies of its own id). A
    header written by the sender or by any other server is never trusted, so a forged
    ``From`` with a forged ``dmarc=pass`` is rejected."""
    domain = re.escape(sender.rsplit("@", 1)[-1].casefold())
    trusted = trusted_authserv_id.strip().casefold()
    aligned_dmarc = re.compile(rf"^dmarc=pass\b.*\bheader\.from={domain}(?![\w.-])")
    aligned_dkim = re.compile(rf"^dkim=pass\b.*\bheader\.d={domain}(?![\w.-])")
    aligned_dkim_i = re.compile(rf"^dkim=pass\b.*\bheader\.i=[^\s;]*@{domain}(?![\w.-])")
    for header in message.get_all("Authentication-Results", []):
        parts = [p.strip() for p in str(header).casefold().split(";")]
        if not parts or not parts[0] or parts[0].split()[0] != trusted:
            continue
        return any(
            aligned_dmarc.search(r) or aligned_dkim.search(r) or aligned_dkim_i.search(r)
            for r in parts[1:]
        )  # the topmost trusted header decides; older copies are ignored
    return False


def docx_text(data: bytes) -> str:
    """The text of a ``.docx``: paragraphs, and each table row as its cells joined by `` | ``
    (a merged cell repeats its text over the columns it covers)."""
    lines: list[str] = []
    for block in Document(io.BytesIO(data)).iter_inner_content():
        if isinstance(block, Table):
            lines += [
                " | ".join(" / ".join(cell.text.splitlines()) for cell in row.cells)
                for row in block.rows
            ]
        else:
            lines.append(block.text)
    return "\n".join(line for line in lines if line.strip())


def _attachments(message: EmailMessage) -> list[str]:
    texts: list[str] = []
    for part in message.iter_attachments():
        name = str(part.get_filename() or "")
        if part.get_content_type() != DOCX_TYPE and not name.casefold().endswith(".docx"):
            continue
        content = part.get_payload(decode=True)
        try:
            texts.append(f"Pièce jointe « {name or 'plan.docx'} » :\n{docx_text(bytes(content))}")
        except Exception as exc:  # python-docx raises several types for corrupt files
            logger.warning("unreadable .docx attachment ignored (%s)", type(exc).__name__)
    return texts


def read(
    raw: bytes,
    senders: list[str],
    trusted_authserv_id: str,
    today: date,
    tz: tzinfo,
    cutoff: datetime | None = None,
) -> Mail | None:
    """The e-mail ``raw`` if it comes exactly from one of ``senders``, the receiving server
    authenticated it and its ``Date`` header is not before ``cutoff``, else None. Its day is
    that of its ``Date`` header in ``tz`` (Tempo's timezone); without one, ``today``."""
    message = BytesParser(policy=default_policy).parsebytes(raw)
    if not isinstance(message, EmailMessage):
        return None
    sender = parseaddr(str(message.get("From", "")))[1]
    if sender.casefold() not in {s.casefold() for s in senders}:
        return None  # the server search is not trusted alone
    dated = getattr(message.get("Date"), "datetime", None)
    sent = None if dated is None else dated.astimezone(tz)
    if cutoff is not None and sent is not None and sent < cutoff:
        return None
    if not authenticated(message, sender, trusted_authserv_id):
        logger.warning("coach e-mail ignored: sender authentication not proven")
        return None
    body = message.get_body(preferencelist=("plain", "html"))
    content = "" if body is None else body.get_content()
    subject = str(message.get("Subject", ""))
    parts = [f"Objet : {subject}", str(content), *_attachments(message)]
    return Mail(
        str(message.get("Message-ID", "")).strip().strip("<>")
        or hashlib.sha256(raw).hexdigest()[:32],
        today if sent is None else sent.date(),
        "\n\n".join(parts),
        subject,
    )


class Mailbox:
    def __init__(
        self,
        host: str,
        user: str,
        password: str,
        senders: list[str],
        trusted_authserv_id: str,
        tz: tzinfo,
        *,
        mailbox: str = "INBOX",
        port: int = 993,
        cutoff: datetime | None = None,
        timeout: float = 60.0,
        max_bytes: int = 1_000_000,
    ) -> None:
        if not senders or any(
            "@" not in sender or any(c in sender for c in '"\\\r\n ') for sender in senders
        ):
            raise ValueError("each sender must be one plain e-mail address")
        self._host, self._port, self._user, self._password = host, port, user, password
        self._senders, self._authserv, self._mailbox = senders, trusted_authserv_id, mailbox
        self._tz, self._cutoff, self._timeout, self._max_bytes = tz, cutoff, timeout, max_bytes

    def fetch(self, since: date, today: date) -> list[Mail]:
        """The senders' authenticated e-mails received since ``since`` (a day), none sent
        before the cutoff, oldest first."""
        mails: list[Mail] = []
        context = ssl.create_default_context()
        with imaplib.IMAP4_SSL(
            self._host, self._port, ssl_context=context, timeout=self._timeout
        ) as imap:
            imap.login(self._user, self._password)
            status, _ = imap.select(self._mailbox, readonly=True)
            if status != "OK":
                raise RuntimeError("cannot open the configured mailbox")
            senders = ["FROM", f'"{self._senders[0]}"']
            for sender in self._senders[1:]:  # IMAP's OR takes two keys: nested, in prefix
                senders = ["OR", *senders, "FROM", f'"{sender}"']
            status, data = imap.uid(
                "SEARCH",
                *senders,
                "SINCE",
                f"{since.day:02d}-{_MONTHS[since.month - 1]}-{since.year}",
                "SMALLER",
                str(self._max_bytes + 1),
            )
            if status != "OK":
                raise RuntimeError("IMAP search failed")
            for uid in (data[0] or b"").split():
                status, parts = imap.uid("FETCH", uid.decode(), "(BODY.PEEK[])")
                raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
                if status == "OK" and isinstance(raw, bytes):
                    mail = read(raw, self._senders, self._authserv, today, self._tz, self._cutoff)
                    mails += [] if mail is None else [mail]
        return mails
