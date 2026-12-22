"""Only the coach's authenticated e-mails are read; their ``.docx`` plan becomes text."""

import io
import logging
from datetime import date, datetime
from email.message import EmailMessage
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

import pytest
from docx import Document

from coachbox.mail import DOCX_TYPE, Mailbox, authenticated, read

COACH, MX = "coach@club.be", "mx.google.com"
TODAY = date(2026, 11, 20)
TZ = ZoneInfo("Europe/Brussels")
PASS = f"{MX}; dkim=pass header.d=club.be; dmarc=pass header.from=club.be"


def test_sender_authentication_results() -> None:
    def msg(*results: str) -> EmailMessage:
        m = EmailMessage()
        for value in results:
            m["Authentication-Results"] = value
        return m

    assert authenticated(msg("mx.google.com; dkim=pass header.i=@club.be"), COACH, MX)
    assert authenticated(msg("mx.google.com; dmarc=pass (p=none) header.from=club.be"), COACH, MX)
    assert authenticated(msg("MX.Google.com; dkim=pass header.d=club.be; spf=pass"), COACH, MX)
    # Wrong domain, failures, nothing at all.
    assert not authenticated(msg("mx.google.com; dkim=pass header.d=evil.test"), COACH, MX)
    assert not authenticated(msg("mx.google.com; dkim=pass header.d=club.be.evil"), COACH, MX)
    assert not authenticated(msg("mx.google.com; dmarc=pass header.from=evil.test"), COACH, MX)
    assert not authenticated(msg("mx.google.com; dmarc=fail; dkim=none"), COACH, MX)
    assert not authenticated(msg(), COACH, MX)
    # Forged by the sender or written by another server: never trusted.
    assert not authenticated(msg("evil.example; dmarc=pass header.from=club.be"), COACH, MX)
    # The topmost trusted header decides; an older forged "pass" below it is ignored.
    forged = msg(
        "mx.google.com; dmarc=fail header.from=club.be",
        "mx.google.com; dmarc=pass header.from=club.be",
    )
    assert not authenticated(forged, COACH, MX)


def plan_docx() -> bytes:
    """A weekly plan with the structure of the coach's real documents (invented text): a 1x2
    table ``S3 | 23 au 29/11/2026``, then a merged banner row and rows of a label followed by
    seven cells, Monday..Sunday, without weekday names."""
    document = Document()
    heading = document.add_table(rows=1, cols=2)
    heading.rows[0].cells[0].text, heading.rows[0].cells[1].text = "S3", "23 au 29/11/2026"
    rows = {
        "Thème de la séance": ["Repos", "", "Test VMA", "", "Endurance", "", "Sortie\nLongue"],
        "Contenu": ["", "", "RAC : 10 \u2018", "", "1h15\u2019\n3x80m r 30\u2019\u2019", "", ""],
    }
    table = document.add_table(rows=3, cols=8)
    table.rows[0].cells[0].merge(table.rows[0].cells[7]).text = "VMA 17,4"
    for index, (label, cells) in enumerate(rows.items(), start=1):
        for column, value in enumerate([label, *cells]):
            table.rows[index].cells[column].text = value
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def coach_message(sender: str = f"Coach <{COACH}>", results: str = PASS) -> EmailMessage:
    """The headers of a coach's e-mail, without its content."""
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, "me@example.org", "Plan"
    m["Message-ID"], m["Date"] = "<m1@club.be>", "Fri, 20 Nov 2026 19:02:00 +0100"
    m["Authentication-Results"] = results
    return m


def message(
    sender: str = f"Coach <{COACH}>", results: str = PASS, docx: bytes | None = None
) -> bytes:
    m = coach_message(sender, results)
    m.set_content("Bonne semaine !")
    if docx is not None:
        m.add_attachment(docx, maintype="application", subtype="octet-stream", filename="S3.docx")
    return m.as_bytes()


def test_only_the_exact_authenticated_sender_is_read() -> None:
    accepted = read(message(), [COACH], MX, date(2026, 1, 1), TZ)
    assert accepted is not None
    assert (accepted.id, accepted.sent) == ("m1@club.be", TODAY)  # day of its Date header
    assert "Objet : Plan" in accepted.text and "Bonne semaine !" in accepted.text
    assert read(message("coach@club.be.evil"), [COACH], MX, TODAY, TZ) is None
    assert read(message("autre@club.be"), [COACH], MX, TODAY, TZ) is None
    assert read(message(results=f"{MX}; dmarc=fail"), [COACH], MX, TODAY, TZ) is None


def test_the_day_of_an_e_mail_is_its_day_in_tempos_timezone() -> None:
    m = coach_message()
    m.replace_header("Date", "Sun, 22 Nov 2026 23:30:00 +0000")  # Monday 00:30 in Brussels
    m.set_content("Demain footing 45'")
    accepted = read(m.as_bytes(), [COACH], MX, TODAY, TZ)
    assert accepted is not None and accepted.sent == date(2026, 11, 23)


def test_an_html_only_e_mail_is_read() -> None:
    m = coach_message()
    m.set_content("<p>Mercredi : <b>Sortie 1h30</b></p>", subtype="html")
    accepted = read(m.as_bytes(), [COACH], MX, TODAY, TZ)
    assert accepted is not None and "<p>Mercredi : <b>Sortie 1h30</b></p>" in accepted.text


def test_the_docx_plan_is_read_as_text_with_its_day_columns() -> None:
    accepted = read(message(docx=plan_docx()), [COACH], MX, TODAY, TZ)
    assert accepted is not None
    assert "Pièce jointe « S3.docx » :\nS3 | 23 au 29/11/2026" in accepted.text
    # Empty cells are kept: the fifth column after the label is still Friday.
    assert "Thème de la séance | Repos |  | Test VMA |  | Endurance |  | Sortie / Longue" in (
        accepted.text
    )
    assert "Contenu |  |  | RAC : 10 \u2018 |  | 1h15\u2019 / 3x80m r 30\u2019\u2019 |  | " in (
        accepted.text
    )


def test_an_unreadable_docx_is_skipped() -> None:
    accepted = read(message(docx=b"not a docx"), [COACH], MX, TODAY, TZ)
    assert accepted is not None and "Pièce jointe" not in accepted.text


def test_only_docx_attachments_are_read(caplog: pytest.LogCaptureFixture) -> None:
    m = coach_message()
    m.set_content("Le plan en pièce jointe")
    m.add_attachment(b"\x89PNG", maintype="image", subtype="png")  # without a file name
    maintype, subtype = DOCX_TYPE.split("/")
    m.add_attachment(plan_docx(), maintype=maintype, subtype=subtype)  # without a file name
    with caplog.at_level(logging.WARNING):
        accepted = read(m.as_bytes(), [COACH], MX, TODAY, TZ)
    assert accepted is not None and accepted.text.count("Pièce jointe «") == 1
    assert "Pièce jointe « plan.docx » :\nS3 | 23 au 29/11/2026" in accepted.text
    assert caplog.records == []  # the image is not taken for a .docx


class FakeImap:
    """The IMAP server: every message is returned by the search; ``fetch`` re-checks them."""

    messages: ClassVar[list[bytes]] = []
    calls: ClassVar[list[tuple[Any, ...]]] = []

    def __init__(self, host: str, port: int, **_: Any) -> None:
        self.calls.append(("connect", host, port))

    def __enter__(self) -> "FakeImap":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def login(self, user: str, password: str) -> None:
        self.calls.append(("login", user))

    def select(self, mailbox: str, readonly: bool) -> tuple[str, list[bytes]]:
        self.calls.append(("select", mailbox, readonly))
        return "OK", [b"2"]

    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
        self.calls.append((command, *args))
        if command == "SEARCH":
            return "OK", [b" ".join(str(i).encode() for i in range(len(self.messages)))]
        return "OK", [(b"1 (BODY[] {9}", self.messages[int(args[0])]), b")"]


def test_fetch_searches_only_the_sender_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeImap.messages = [message(), message("Coach <coach@club.be.evil>")]
    FakeImap.calls = []
    monkeypatch.setattr("imaplib.IMAP4_SSL", FakeImap)
    mails = Mailbox("imap.example", "me", "pw", [COACH], MX, TZ).fetch(date(2026, 11, 6), TODAY)
    assert [m.id for m in mails] == ["m1@club.be"]
    assert ("connect", "imap.example", 993) in FakeImap.calls
    assert ("select", "INBOX", True) in FakeImap.calls
    assert (
        "SEARCH",
        "FROM",
        f'"{COACH}"',
        "SINCE",
        "06-Nov-2026",
        "SMALLER",
        "1000001",
    ) in FakeImap.calls
    assert all(call[-1] == "(BODY.PEEK[])" for call in FakeImap.calls if call[0] == "FETCH")


def test_several_senders_are_searched_and_each_authenticated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = "adjoint@athle.be"
    FakeImap.messages = [
        message(),
        message(f"Adjoint <{other}>", results=f"{MX}; dmarc=pass header.from=athle.be"),
        message(f"Adjoint <{other}>"),  # authenticated for club.be, not for its own domain
        message("autre@club.be"),
    ]
    FakeImap.calls = []
    monkeypatch.setattr("imaplib.IMAP4_SSL", FakeImap)
    senders = [COACH, other, "third@club.be"]
    mailbox = Mailbox("imap.example", "me", "pw", senders, MX, TZ, port=143, max_bytes=10)
    assert len(mailbox.fetch(date(2026, 11, 6), TODAY)) == 2
    assert ("connect", "imap.example", 143) in FakeImap.calls
    search = next(call for call in FakeImap.calls if call[0] == "SEARCH")
    # IMAP's OR takes two keys: (COACH OR other) OR third.
    assert search[1:9] == (
        "OR",
        "OR",
        "FROM",
        f'"{COACH}"',
        "FROM",
        f'"{other}"',
        "FROM",
        '"third@club.be"',
    )
    assert search[-2:] == ("SMALLER", "11")


def test_a_mailbox_needs_plain_senders() -> None:
    for senders in ([], ["coach"], [COACH, 'a"b@club.be']):
        with pytest.raises(ValueError, match="sender"):
            Mailbox("imap.example", "me", "pw", senders, MX, TZ)


def test_e_mails_sent_before_since_are_never_read(monkeypatch: pytest.MonkeyPatch) -> None:
    def sent_at(id_: str, when: str | None) -> bytes:
        m = coach_message()
        m.replace_header("Message-ID", f"<{id_}>")
        del m["Date"]
        if when is not None:
            m["Date"] = when
        m.set_content("Demain footing 45'")
        return m.as_bytes()

    FakeImap.messages = [
        sent_at("before", "Fri, 04 Dec 2026 09:59:59 +0100"),
        sent_at("at", "Fri, 04 Dec 2026 09:00:00 +0000"),  # 10:00 in Brussels
        sent_at("after", "Fri, 04 Dec 2026 10:30:00 +0100"),
        sent_at("undated", None),  # its time unknown: read, as an e-mail of today
    ]
    FakeImap.calls = []
    monkeypatch.setattr("imaplib.IMAP4_SSL", FakeImap)
    since = datetime(2026, 12, 4, 10, 0, tzinfo=TZ)
    mailbox = Mailbox("imap.example", "me", "pw", [COACH], MX, TZ, cutoff=since)
    mails = mailbox.fetch(date(2026, 11, 20), date(2026, 12, 4))
    assert [m.id for m in mails] == ["at", "after", "undated"]
    # The server search is unchanged: IMAP SINCE only knows days.
    assert ("SEARCH", "FROM", f'"{COACH}"', "SINCE", "20-Nov-2026", "SMALLER", "1000001") in (
        FakeImap.calls
    )
