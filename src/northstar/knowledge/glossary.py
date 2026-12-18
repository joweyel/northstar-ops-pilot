"""Glossary: ambiguous customer words resolved by the record status.

MEMO-2026-10 lists four words that mean different things to Finance, QA,
Logistics and Support. The meaning is decided by the records, not by the
wording of the ticket: a "hold" on a QUARANTINE lot is a QA hold, a "hold" on
an account in CREDIT_HOLD is a Finance hold.

When the model's guess and the data disagree, ``resolve`` flags a conflict.
The workflow then makes one attempt with the stronger model and, if the
conflict stays, hands the ticket to a human (rule O1).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from northstar.data.models import Account, Lot, Product, Shipment
from northstar.rules.stability import DO_NOT_USE, QA_HOLD, StabilityVerdict

SOURCE = "MEMO-2026-10"

# Customer words per glossary term.
SYNONYMS: dict[str, tuple[str, ...]] = {
    "hold": ("hold", "on hold", "held", "release the hold"),
    "write-off": ("write-off", "write off", "make us whole", "credit", "refund"),
    "excursion": ("excursion", "warm box", "out of range", "ran warm", "temperature"),
    "reroute": (
        "reroute",
        "redirect",
        "re-route",
        "side building",
        "annex",
        "loading dock",
        "deliver to",
    ),
}

# Company meanings.
FINANCE_CREDIT_HOLD = "FINANCE_CREDIT_HOLD"
QA_QUARANTINE_HOLD = "QA_QUARANTINE_HOLD"
CUSTOMS_HOLD = "CUSTOMS_HOLD"
STANDARD_CREDIT_MEMO = "STANDARD_CREDIT_MEMO"
CARRIER_SUBROGATION = "CARRIER_SUBROGATION"
RECALL_REMEDIATION_CREDIT = "RECALL_REMEDIATION_CREDIT"
TERMINAL_BREACH = "TERMINAL_BREACH"
TELEMETRY_GAP = "TELEMETRY_GAP"
QP_REQUIRED_EXCURSION = "QP_REQUIRED_EXCURSION"
CONTROLLED_REROUTE = "CONTROLLED_REROUTE"
STANDARD_ADDRESS_CORRECTION = "STANDARD_ADDRESS_CORRECTION"
UNRESOLVED = "UNRESOLVED"

# Who owns each meaning, for routing.
OWNER = {
    FINANCE_CREDIT_HOLD: "Finance_Controller",
    QA_QUARANTINE_HOLD: "QA_Qualified_Person",
    CUSTOMS_HOLD: "Ops_Team_Lead",
    STANDARD_CREDIT_MEMO: "Tier1_Support_Agent",
    CARRIER_SUBROGATION: "Carrier_Claims_Specialist",
    RECALL_REMEDIATION_CREDIT: "QA_Qualified_Person",
    TERMINAL_BREACH: "QA_Qualified_Person",
    TELEMETRY_GAP: "QA_Qualified_Person",
    QP_REQUIRED_EXCURSION: "QA_Qualified_Person",
    CONTROLLED_REROUTE: "Compliance_Officer",
    STANDARD_ADDRESS_CORRECTION: "Tier1_Support_Agent",
}


@dataclass(frozen=True)
class Records:
    """The records a ticket points to, as far as they are known.

    Attributes
    ----------
    account : Account | None
        Loaded from the store by the IDs in the ticket, the same for the
        records below.
    shipment : Shipment | None
    lot : Lot | None
    product : Product | None
    stability : StabilityVerdict | None
        Verdict for the shipment's sensor log, if any.
    text : str
        Ticket text, used only for the customs cue.
    """

    account: Account | None = None
    shipment: Shipment | None = None
    lot: Lot | None = None
    product: Product | None = None
    stability: StabilityVerdict | None = None
    text: str = ""


@dataclass(frozen=True)
class Resolution:
    """Meaning of one ambiguous word.

    Attributes
    ----------
    term : str
        Glossary term, for example ``hold``.
    meaning : str
        Company meaning, for example ``QA_QUARANTINE_HOLD``.
    owner_role : str | None
        Role that handles this meaning.
    reason : str
        Which record decided it.
    model_guess : str | None
        The model's meaning, if one was given.
    conflict : bool
        True when the model guess and the data disagree.
    source : str
        Always ``MEMO-2026-10``.
    """

    term: str
    meaning: str
    owner_role: str | None
    reason: str
    model_guess: str | None = None
    conflict: bool = False
    source: str = field(default=SOURCE)


def find_terms(text: str) -> list[str]:
    """Glossary terms whose customer words appear in a text.

    Parameters
    ----------
    text : str
        Ticket subject and body.

    Returns
    -------
    list[str]
        Terms in glossary order, each at most once.

    Examples
    --------
    >>> find_terms("Please release the hold on our order")
    ['hold']
    """
    lower = text.lower()
    found = []
    for term, words in SYNONYMS.items():
        if any(re.search(rf"\b{re.escape(w)}\b", lower) for w in words):
            found.append(term)
    return found


def matched_words(term: str, text: str) -> list[str]:
    """Customer words of one glossary term that appear in a text.

    Parameters
    ----------
    term : str
        Glossary term from ``SYNONYMS``.
    text : str
        Ticket subject and body.

    Returns
    -------
    list[str]
        The matching words, in ``SYNONYMS`` order.

    Examples
    --------
    >>> matched_words("write-off", "Please issue a credit memo")
    ['credit']
    """
    lower = text.lower()
    return [
        w for w in SYNONYMS.get(term, ()) if re.search(rf"\b{re.escape(w)}\b", lower)
    ]


def _meaning(term: str, rec: Records) -> tuple[str, str]:
    """Decide the meaning of a term from the records.

    Parameters
    ----------
    term : str
        Glossary term.
    rec : Records
        The loaded records.

    Returns
    -------
    tuple[str, str]
        The meaning and the reason.
    """
    if term == "hold":
        if rec.lot is not None and rec.lot.lot_status == "QUARANTINE":
            return QA_QUARANTINE_HOLD, f"Lot {rec.lot.lot_id} is QUARANTINE"
        if rec.account is not None and rec.account.account_status == "CREDIT_HOLD":
            return (
                FINANCE_CREDIT_HOLD,
                f"Account {rec.account.account_id} is CREDIT_HOLD",
            )
        if rec.shipment is not None and rec.shipment.shipment_status == "HELD_QA":
            return QA_QUARANTINE_HOLD, f"Shipment {rec.shipment.shipment_id} is HELD_QA"
        if rec.shipment is not None and rec.shipment.shipment_status == "HELD_FINANCE":
            return (
                FINANCE_CREDIT_HOLD,
                f"Shipment {rec.shipment.shipment_id} is HELD_FINANCE",
            )
        if "customs" in rec.text.lower():
            return (
                CUSTOMS_HOLD,
                "No QA or Finance hold in the records and the ticket mentions customs",
            )
        return UNRESOLVED, "No record explains the hold"
    if term == "write-off":
        if rec.shipment is not None and rec.shipment.subrogation_open:
            return (
                CARRIER_SUBROGATION,
                f"Shipment {rec.shipment.shipment_id} has subrogation_open",
            )
        if rec.lot is not None and rec.lot.lot_status == "RECALL":
            return RECALL_REMEDIATION_CREDIT, f"Lot {rec.lot.lot_id} is RECALL"
        if rec.shipment is not None:
            return STANDARD_CREDIT_MEMO, "No subrogation and no recall on the shipment"
        return UNRESOLVED, "No shipment to check"
    if term == "excursion":
        if rec.stability is None:
            return UNRESOLVED, "No sensor log"
        verdict = rec.stability.verdict
        if verdict == DO_NOT_USE:
            return TERMINAL_BREACH, "Stability verdict DO_NOT_USE"
        if verdict == QA_HOLD:
            return TELEMETRY_GAP, "Telemetry gap in the sensor log"
        return QP_REQUIRED_EXCURSION, f"Stability verdict {verdict}"
    if term == "reroute":
        if rec.product is None:
            return UNRESOLVED, "No product to check"
        if rec.product.is_controlled:
            return (
                CONTROLLED_REROUTE,
                f"{rec.product.product_id} is controlled (SOP-04)",
            )
        return (
            STANDARD_ADDRESS_CORRECTION,
            f"{rec.product.product_id} is not controlled",
        )
    raise ValueError(f"unknown glossary term: {term}")


def resolve(term: str, rec: Records, model_guess: str | None = None) -> Resolution:
    """Resolve one ambiguous word by the record status.

    Parameters
    ----------
    term : str
        Glossary term from ``SYNONYMS``.
    rec : Records
        The records the ticket points to.
    model_guess : str | None, optional
        The meaning the model proposed.

    Returns
    -------
    Resolution
        The meaning decided by the data. ``conflict`` is True when a model
        guess was given and differs, or when the data cannot decide.

    Raises
    ------
    ValueError
        For a term that is not in the glossary.
    """
    meaning, reason = _meaning(term, rec)
    conflict = meaning == UNRESOLVED or (
        model_guess is not None and model_guess != meaning
    )
    return Resolution(
        term=term,
        meaning=meaning,
        owner_role=OWNER.get(meaning),
        reason=reason,
        model_guess=model_guess,
        conflict=conflict,
    )
