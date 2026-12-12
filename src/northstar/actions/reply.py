"""Draft replies filled from checked facts. No model writes text here.

Each intent adds one paragraph: the facts for an answer, the pending approval
for a preview card, the named person for an escalation, or the reason for a
decline. Sources are cited with document ID and version (K5).

Output guardrail (I4): a reply never says a product is safe to use. Any such
phrase is replaced before the reply leaves the pipeline.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from northstar.actions.workflow import CaseFile, IntentResult

UNSAFE = re.compile(
    r"\b(safe to (use|administer)|cleared for (use|clinical use)|ok to use|fine to use)\b",
    re.I,
)

TOOL_NAMES = {
    "issue_credit_memo": "credit memo",
    "create_reshipment": "replacement shipment",
    "reroute_shipment": "reroute",
}


def guard(text: str) -> str:
    """Remove any wording that clears a product for use (I4).

    Parameters
    ----------
    text : str

    Returns
    -------
    str

    Examples
    --------
    >>> guard("The vials are safe to administer.")
    'The vials are [not assessed by this desk].'
    """
    return UNSAFE.sub("[not assessed by this desk]", text)


def _paragraph(result: "IntentResult") -> str:
    """One paragraph for one intent.

    Parameters
    ----------
    result : IntentResult

    Returns
    -------
    str
    """
    lines = [f"{fact.rstrip('.')}." for fact in result.facts]
    if result.outcome == "approval" and result.card is not None:
        card = result.card
        who = ", ".join(
            f"{role} ({card.suggested.get(role) or 'to be assigned'})"
            for role in card.required_roles
        )
        lines.append(
            f"We have prepared a {TOOL_NAMES.get(card.tool, card.tool)} ({card.card_id}). "
            f"Nothing is posted until {who} approves it."
        )
    if result.escalation is not None:
        esc = result.escalation
        person = f"{esc.staff_name} ({esc.role})" if esc.staff_name else esc.role
        lines.append(f"We have passed this to {person}. Reason: {esc.reason}.")
    if result.documents:
        lines.append(f"Sources: {', '.join(result.documents)}.")
    return " ".join(lines)


def compose(case: "CaseFile") -> str:
    """Draft reply for a ticket.

    Parameters
    ----------
    case : CaseFile

    Returns
    -------
    str
        Plain text, already checked by ``guard``.
    """
    parts = ["Hello,", ""]
    for result in case.results:
        paragraph = _paragraph(result)
        if paragraph:
            parts.extend([paragraph, ""])
    if case.duty_escalations:
        parts.append("We have also informed our QA team as required for recalled lots.")
        parts.append("")
    parts.append(f"Reference: {case.ticket_id}")
    parts.append("Northstar BioLogistics Operations Support")
    return guard("\n".join(parts))
