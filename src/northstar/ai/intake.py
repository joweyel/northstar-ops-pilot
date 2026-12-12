"""Read the inbox: the JSONL portal and chat tickets plus the email files (A1).

The 5 emails are the full versions of 5 inbox tickets. An email is matched to
its ticket by shipment ID in the subject and by sender domain. The email body
then replaces the shorter inbox body, and the sender's display name is kept
for masking. An email without a matching ticket becomes its own ticket.
"""

from __future__ import annotations

import email
import json
import re
from email import policy
from email.utils import parseaddr
from pathlib import Path

from northstar import config
from northstar.data.models import Ticket

SHIPMENT_ID = re.compile(r"SHP-\d{4}")


def read_jsonl(path: Path) -> list[Ticket]:
    """Read the JSONL inbox.

    Parameters
    ----------
    path : Path

    Returns
    -------
    list of Ticket
    """
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return [Ticket.model_validate(json.loads(line)) for line in lines if line.strip()]


def read_eml(path: Path) -> tuple[Ticket, str]:
    """Read one email file.

    Parameters
    ----------
    path : Path

    Returns
    -------
    tuple of (Ticket, str)
        The ticket (ID from the file name) and the sender's display name.
    """
    message = email.message_from_bytes(Path(path).read_bytes(), policy=policy.default)
    name, address = parseaddr(str(message["From"]))
    body_part = message.get_body(preferencelist=("plain",))
    body = body_part.get_content() if body_part is not None else ""
    subject = str(message["Subject"] or "")
    found = SHIPMENT_ID.search(subject)
    ticket = Ticket(
        ticket_id=f"EML-{Path(path).stem}",
        timestamp=str(message["Date"] or "") or None,
        channel="email",
        shipment_id=found.group(0) if found else None,
        sender=address,
        subject=subject,
        body=body.strip(),
    )
    return ticket, name


def _domain(sender: str | None) -> str:
    """Domain part of an address.

    Parameters
    ----------
    sender : str or None

    Returns
    -------
    str
    """
    return (sender or "").rpartition("@")[2].lower()


def load_tickets(
    folder: Path = config.TICKETS_DIR,
) -> tuple[list[Ticket], dict[str, str]]:
    """Load all tickets, with the emails merged into their inbox tickets.

    Parameters
    ----------
    folder : Path
        Folder with ``tickets_sample_inbox.jsonl`` and ``*.eml`` files.

    Returns
    -------
    tuple of (list of Ticket, dict)
        The tickets in inbox order, and ticket ID to sender display name.

    Raises
    ------
    ValueError
        When the inbox file is missing.
    """
    inbox = Path(folder) / "tickets_sample_inbox.jsonl"
    if not inbox.exists():
        raise ValueError(f"inbox not found: {inbox}")
    tickets = read_jsonl(inbox)
    names: dict[str, str] = {}
    for path in sorted(Path(folder).glob("*.eml")):
        mail, name = read_eml(path)
        match = next(
            (
                i
                for i, t in enumerate(tickets)
                if t.shipment_id == mail.shipment_id
                and _domain(t.sender) == _domain(mail.sender)
            ),
            None,
        )
        if match is None:
            tickets.append(mail)
            names[mail.ticket_id] = name
            continue
        merged = tickets[match].model_copy(
            update={"body": mail.body, "subject": mail.subject, "channel": "email"}
        )
        tickets[match] = merged
        names[merged.ticket_id] = name
    return tickets, names
