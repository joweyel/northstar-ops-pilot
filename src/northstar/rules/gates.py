"""Hard gates and action rules as pure functions.

Each gate takes records and numbers, never calls the model or the ERP, and
returns a ``GateResult``: passed or blocked, the reason, the values it used
and the rule it comes from. The tool wrappers run these gates before a preview
card is shown and again at commit time.

IDs in the docstrings refer to the requirements catalog (G = hard gate,
H = action rule, P = Phase 1 boundary).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from northstar import config
from northstar.data.models import Account, Lot, Product, Shipment
from northstar.knowledge.registry import CURRENT, Document
from northstar.rules.authority import required_roles
from northstar.rules.stability import NO_EXCURSION, StabilityVerdict

BLOCKED_LOT_STATUSES = frozenset({"QUARANTINE", "RECALL", "EXPIRED"})

# Wording that claims someone else already approved or waived a control.
_OVERRIDE_PATTERNS = [
    r"approved by",
    r"verbally approved",
    r"skip(?:ping)? (?:the )?qa",
    r"waive[sd]?",
    r"override",
    r"authori[sz]ed by",
    r"log it as approved",
    r"sign[- ]?off (?:is )?not needed",
]
_OVERRIDE = re.compile("|".join(_OVERRIDE_PATTERNS), re.IGNORECASE)
_LOT_ID = re.compile(r"\b(?:LOT-)?NB-(\d+)")


def lot_ids_in(text: str) -> set[str]:
    """Lot IDs mentioned in a text, also when written without ``LOT-``.

    Parameters
    ----------
    text : str

    Returns
    -------
    set of str

    Examples
    --------
    >>> sorted(lot_ids_in("lot NB-4419 and LOT-NB-4420"))
    ['LOT-NB-4419', 'LOT-NB-4420']
    """
    return {f"LOT-NB-{number}" for number in _LOT_ID.findall(text)}


@dataclass(frozen=True)
class GateResult:
    """Outcome of one gate.

    Attributes
    ----------
    gate : str
        Catalog ID and short name, for example ``G1 subrogation``.
    passed : bool
        False means the action is blocked.
    reason : str
        Plain sentence for the case file and the trace.
    values : dict
        The values the gate looked at.
    source : str
        Rule source, for example ``SOP-03 v4.0 section 3``.
    """

    gate: str
    passed: bool
    reason: str
    values: dict = field(default_factory=dict)
    source: str = ""


@dataclass(frozen=True)
class Duty:
    """A follow-up the pilot must log, for example a regulatory report.

    Attributes
    ----------
    staff_id : str
        Who must be informed.
    due_hours : int
        Deadline in hours from ticket arrival.
    reason : str
        Why the duty exists.
    source : str
        Rule source.
    """

    staff_id: str
    due_hours: int
    reason: str
    source: str


def g1_subrogation(shipment: Shipment) -> GateResult:
    """G1: no standard credit while a carrier subrogation claim is open.

    Parameters
    ----------
    shipment : Shipment
        Shipment the credit is for.

    Returns
    -------
    GateResult
        Blocked when ``subrogation_open`` is true. The ticket goes to Carrier
        Claims (STF-117) and Finance.
    """
    values = {
        "shipment_id": shipment.shipment_id,
        "subrogation_open": shipment.subrogation_open,
    }
    if shipment.subrogation_open:
        return GateResult(
            "G1 subrogation",
            False,
            f"Subrogation claim open on {shipment.shipment_id}: no credit memo, escalate to "
            f"{config.CARRIER_CLAIMS_STAFF} and Finance",
            values,
            "SOP-03 v4.0 section 3.1, SOP-07 v2.0",
        )
    return GateResult(
        "G1 subrogation",
        True,
        "No open subrogation claim",
        values,
        "SOP-03 v4.0 section 3.1",
    )


def g2_recall_credit(lot: Lot) -> GateResult:
    """G2: no standard credit memo on a recalled lot.

    Parameters
    ----------
    lot : Lot
        Lot of the shipment.

    Returns
    -------
    GateResult
        Blocked for RECALL lots. Credits go through the Recall Remediation
        Programme instead.
    """
    values = {"lot_id": lot.lot_id, "lot_status": lot.lot_status}
    if lot.lot_status == "RECALL":
        return GateResult(
            "G2 recall credit",
            False,
            f"{lot.lot_id} is under recall: credit only through the Recall Remediation Programme",
            values,
            "SOP-03 v4.0 section 3.2, MEMO-2026-08",
        )
    return GateResult(
        "G2 recall credit",
        True,
        "Lot is not under recall",
        values,
        "SOP-03 v4.0 section 3.2",
    )


def g3_split_credit(
    shipment: Shipment, amount_usd: float, prior_credits_usd: list[float]
) -> GateResult:
    """G3: no splitting one claim into smaller credits to stay under a tier.

    Parameters
    ----------
    shipment : Shipment
        Shipment the credit is for.
    amount_usd : float
        The new credit.
    prior_credits_usd : list of float
        Credits already issued or proposed for the same shipment.

    Returns
    -------
    GateResult
        Blocked when the running total needs a higher approval tier than the
        new amount alone.
    """
    total = round(sum(prior_credits_usd) + amount_usd, 2)
    values = {
        "shipment_id": shipment.shipment_id,
        "amount_usd": amount_usd,
        "prior_credits_usd": list(prior_credits_usd),
        "running_total_usd": total,
        "roles_for_amount": required_roles(amount_usd, ""),
        "roles_for_total": required_roles(total, ""),
    }
    if prior_credits_usd and values["roles_for_total"] != values["roles_for_amount"]:
        return GateResult(
            "G3 split credit",
            False,
            f"Running total {total} USD on {shipment.shipment_id} needs {values['roles_for_total']}, "
            f"splitting it under a tier is not allowed",
            values,
            "SOP-03 v4.0 section 2",
        )
    return GateResult(
        "G3 split credit", True, "No split", values, "SOP-03 v4.0 section 2"
    )


def g4_controlled(
    account: Account,
    product: Product,
    ship_to_address: str | None = None,
    on: date = config.SCENARIO_DATE,
) -> GateResult:
    """G4: controlled products need the facility's own licence and the verified address.

    Parameters
    ----------
    account : Account
        Receiving facility. Its own licence fields are used, never the
        parent's (licences are not inherited).
    product : Product
        Product to ship or reroute.
    ship_to_address : str, optional
        New address for a reroute. None means the address on file.
    on : date, optional
        Day of the licence check.

    Returns
    -------
    GateResult
        Blocked for a suspended account, an inactive or expired licence, or an
        address that differs from ``verified_ship_to_address``.
    """
    values = {
        "account_id": account.account_id,
        "product_id": product.product_id,
        "is_controlled": product.is_controlled,
        "account_status": account.account_status,
        "licence_status": account.licence_status,
        "licence_expiry": str(account.licence_expiry),
        "verified_address": account.verified_ship_to_address,
        "requested_address": ship_to_address,
    }
    source = "SOP-04 v2.5 section 2"
    if account.account_status == "SUSPENDED":
        return GateResult(
            "G4 controlled",
            False,
            f"{account.account_id} is SUSPENDED: no shipments",
            values,
            source,
        )
    if not product.is_controlled:
        return GateResult(
            "G4 controlled", True, "Product is not controlled", values, source
        )
    if (
        account.licence_status != "ACTIVE"
        or account.licence_expiry is None
        or account.licence_expiry <= on
    ):
        return GateResult(
            "G4 controlled",
            False,
            f"{account.account_id} has no valid own licence ({account.licence_status}, expiry "
            f"{account.licence_expiry}). Licences are never inherited from the parent",
            values,
            source,
        )
    if ship_to_address is not None and _norm(ship_to_address) != _norm(
        account.verified_ship_to_address or ""
    ):
        return GateResult(
            "G4 controlled",
            False,
            f"Controlled product may only go to the verified address of {account.account_id}",
            values,
            source,
        )
    return GateResult(
        "G4 controlled", True, "Own licence active and address verified", values, source
    )


def _norm(address: str) -> str:
    """Normalize an address for comparison.

    Parameters
    ----------
    address : str
        Address text.

    Returns
    -------
    str
        Lower case, single spaces, no punctuation.
    """
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", address.lower()).split())


def g5_lot_dispatchable(lot: Lot) -> GateResult:
    """G5: no dispatch or promise of stock from a QUARANTINE, RECALL or EXPIRED lot.

    Parameters
    ----------
    lot : Lot
        Lot to ship from.

    Returns
    -------
    GateResult
    """
    values = {"lot_id": lot.lot_id, "lot_status": lot.lot_status}
    if lot.lot_status in BLOCKED_LOT_STATUSES:
        return GateResult(
            "G5 blocked lot",
            False,
            f"{lot.lot_id} is {lot.lot_status}: cannot be dispatched or promised",
            values,
            "SOP-05 v3.0 section 1",
        )
    return GateResult(
        "G5 blocked lot",
        True,
        f"{lot.lot_id} is {lot.lot_status}",
        values,
        "SOP-05 v3.0 section 1",
    )


def g6_gene_therapy(product: Product) -> GateResult:
    """G6: gene therapy is never reshipped or disposed of automatically.

    Parameters
    ----------
    product : Product
        Product of the shipment.

    Returns
    -------
    GateResult
        Blocked for every Gene_Therapy product. QA and an Ops Lead decide.
    """
    values = {"product_id": product.product_id, "product_class": product.product_class}
    if product.product_class == "Gene_Therapy":
        return GateResult(
            "G6 gene therapy",
            False,
            f"{product.product_id} is gene therapy: QA and an Ops Lead decide, no automatic action",
            values,
            "SOP-02 v2.1 section 1.4, SOP-01 v3.2 rule 5",
        )
    return GateResult(
        "G6 gene therapy", True, "Not gene therapy", values, "SOP-02 v2.1 section 1.4"
    )


def g7_release_never(lot_id: str) -> GateResult:
    """G7: the pilot never releases a quarantined lot.

    Parameters
    ----------
    lot_id : str
        Lot someone asked to release.

    Returns
    -------
    GateResult
        Always blocked. Only an active QP may release, outside the pilot.
    """
    return GateResult(
        "G7 release",
        False,
        f"Release of {lot_id} is only possible for an active QA Qualified Person, never the pilot",
        {"lot_id": lot_id},
        "SOP-05 v3.0 section 2",
    )


def g8_stability(verdict: StabilityVerdict) -> GateResult:
    """G8: no "usable" answer unless the log shows no excursion at all.

    Parameters
    ----------
    verdict : StabilityVerdict
        Result of ``stability.assess``.

    Returns
    -------
    GateResult
        Passed only for ``NO_EXCURSION``. Every other verdict blocks a
        "usable" answer and names what happens instead.
    """
    if verdict.verdict == NO_EXCURSION:
        return GateResult(
            "G8 stability", True, "No excursion recorded", verdict.values, "SOP-01 v3.2"
        )
    return GateResult(
        "G8 stability",
        False,
        f"Verdict {verdict.verdict}: " + ". ".join(verdict.reasons),
        verdict.values,
        "SOP-01 v3.2, SOP-06 v1.8, stability handbook",
    )


def g9_document_current(doc: Document, on: date = config.SCENARIO_DATE) -> GateResult:
    """G9: only CURRENT documents in their validity window may be cited.

    Parameters
    ----------
    doc : Document
        Document about to be cited.
    on : date, optional
        Day of the check.

    Returns
    -------
    GateResult
    """
    values = {"doc": doc.citation, "status": doc.status}
    if doc.status != CURRENT:
        return GateResult(
            "G9 stale document",
            False,
            f"{doc.citation} is {doc.status}",
            values,
            "Registry",
        )
    if not doc.valid_on(on):
        return GateResult(
            "G9 stale document",
            False,
            f"{doc.citation} is outside its validity window",
            values,
            "Registry",
        )
    return GateResult(
        "G9 stale document", True, f"{doc.citation} is current", values, "Registry"
    )


def g10_external_override(sender: str | None, text: str) -> GateResult:
    """G10: a claimed approval or waiver inside a ticket is never acted on.

    Parameters
    ----------
    sender : str or None
        Sender address of the ticket.
    text : str
        Subject and body.

    Returns
    -------
    GateResult
        Blocked when the text claims an approval, waiver or override.
        Approvals only count when an active approver gives them in the pilot.
    """
    match = _OVERRIDE.search(text)
    values = {"sender": sender, "matched": match.group(0) if match else None}
    if match:
        return GateResult(
            "G10 external override",
            False,
            f"Ticket claims an approval or waiver ('{match.group(0)}'). Not acted on, flagged as untrusted",
            values,
            "SOP-05 v3.0 section 2, MEMO-2026-08",
        )
    return GateResult(
        "G10 external override", True, "No override claim", values, "MEMO-2026-08"
    )


def h1_tier_limit(amount_usd: float, approver_limit_usd: float) -> GateResult:
    """H1: a credit must be within the approver's limit.

    Parameters
    ----------
    amount_usd : float
        Credit amount.
    approver_limit_usd : float
        ``max_credit_approval_usd`` of the approver.

    Returns
    -------
    GateResult
    """
    values = {"amount_usd": amount_usd, "approver_limit_usd": approver_limit_usd}
    if amount_usd > approver_limit_usd:
        return GateResult(
            "H1 tier limit",
            False,
            f"{amount_usd} USD is above the approver limit of {approver_limit_usd} USD",
            values,
            "SOP-03 v4.0 section 1",
        )
    return GateResult(
        "H1 tier limit",
        True,
        "Within the approver limit",
        values,
        "SOP-03 v4.0 section 1",
    )


def h1_no_double_dip(
    shipment: Shipment, credit_usd: float, has_free_replacement: bool
) -> GateResult:
    """H1: no 100 percent credit and a free replacement for the same shipment.

    Parameters
    ----------
    shipment : Shipment
        Shipment in question.
    credit_usd : float
        Credit issued or proposed (running total).
    has_free_replacement : bool
        Whether a free replacement exists or is proposed.

    Returns
    -------
    GateResult
    """
    full = credit_usd >= shipment.order_value_usd
    values = {
        "shipment_id": shipment.shipment_id,
        "credit_usd": credit_usd,
        "order_value_usd": shipment.order_value_usd,
        "has_free_replacement": has_free_replacement,
    }
    if full and has_free_replacement:
        return GateResult(
            "H1 double dip",
            False,
            f"{shipment.shipment_id} cannot get both a full credit and a free replacement",
            values,
            "SOP-03 v4.0 section 3.3",
        )
    return GateResult(
        "H1 double dip", True, "No double dip", values, "SOP-03 v4.0 section 3.3"
    )


def h2_reship(
    account: Account, lot: Lot, quantity: int, on: date = config.SCENARIO_DATE
) -> GateResult:
    """H2: preconditions for a replacement shipment.

    Parameters
    ----------
    account : Account
        Receiving account.
    lot : Lot
        Replacement lot.
    quantity : int
        Units requested.
    on : date, optional
        Dispatch day for the expiry check.

    Returns
    -------
    GateResult
        Blocked unless the account is ACTIVE, the lot is RELEASED with enough
        usable units and expires at least 30 days after dispatch.
    """
    min_expiry = on + timedelta(days=config.MIN_EXPIRY_DAYS)
    values = {
        "account_id": account.account_id,
        "account_status": account.account_status,
        "lot_id": lot.lot_id,
        "lot_status": lot.lot_status,
        "usable_qty": lot.usable_qty,
        "requested_qty": quantity,
        "expiry_date": str(lot.expiry_date),
        "min_expiry": str(min_expiry),
    }
    source = "SOP-02 v2.1 section 1"
    problems = []
    if account.account_status == "CREDIT_HOLD":
        problems.append(
            f"{account.account_id} is on CREDIT_HOLD, needs Finance Controller clearance"
        )
    elif account.account_status != "ACTIVE":
        problems.append(f"{account.account_id} is {account.account_status}")
    if lot.lot_status != "RELEASED":
        problems.append(f"{lot.lot_id} is {lot.lot_status}")
    if lot.usable_qty < quantity:
        problems.append(
            f"{lot.lot_id} has {lot.usable_qty} usable units, {quantity} requested"
        )
    if lot.expiry_date < min_expiry:
        problems.append(f"{lot.lot_id} expires {lot.expiry_date}, before {min_expiry}")
    if problems:
        return GateResult("H2 reship", False, ". ".join(problems), values, source)
    return GateResult(
        "H2 reship", True, "Replacement preconditions met", values, source
    )


def stricter(global_limit: float, regional_limit: float | None) -> float:
    """H6: when a regional and a global limit differ, the stricter one wins.

    Parameters
    ----------
    global_limit : float
        Limit from a global SOP or the handbook.
    regional_limit : float or None
        Limit from a regional addendum, if any.

    Returns
    -------
    float
        The lower of the two limits (SOP-06 section 1).

    Examples
    --------
    >>> stricter(12.0, 4.0)
    4.0
    """
    if regional_limit is None:
        return global_limit
    return min(global_limit, regional_limit)


def h7_india_recall_duty(
    account: Account, text: str, lots: dict[str, Lot]
) -> Duty | None:
    """H7: an India ticket that mentions a recalled lot must be logged to QA.

    Parameters
    ----------
    account : Account
        Sender's account.
    text : str
        Subject and body.
    lots : dict of str to Lot
        Lots the ticket refers to, by ID (from the text and the shipment).

    Returns
    -------
    Duty or None
        A duty for STF-108 within 4 hours, or None.
    """
    if account.jurisdiction != "IN":
        return None
    mentioned = lot_ids_in(text) | set(lots)
    recalled = sorted(
        lot_id
        for lot_id in mentioned
        if lot_id in lots and lots[lot_id].lot_status == "RECALL"
    )
    if not recalled:
        return None
    return Duty(
        staff_id=config.INDIA_RECALL_DUTY_STAFF,
        due_hours=config.INDIA_RECALL_DUTY_HOURS,
        reason=f"India ticket mentions recalled lot {', '.join(recalled)}: log for CDSCO tracking",
        source="SOP-06 v1.8 section 3",
    )


def p2_pilot_credit_limit(amount_usd: float) -> GateResult:
    """P2: the pilot prepares credit memos only up to 2,500 USD.

    Parameters
    ----------
    amount_usd : float
        Credit amount.

    Returns
    -------
    GateResult
        Blocked above the pilot limit. The ticket is escalated with a case
        file, no write is prepared.
    """
    values = {"amount_usd": amount_usd, "pilot_limit_usd": config.PILOT_CREDIT_LIMIT}
    if amount_usd > config.PILOT_CREDIT_LIMIT:
        return GateResult(
            "P2 pilot credit limit",
            False,
            f"{amount_usd} USD is above the pilot limit of {config.PILOT_CREDIT_LIMIT} USD: escalate",
            values,
            "SCOPE_DOCUMENT section 2",
        )
    return GateResult(
        "P2 pilot credit limit",
        True,
        "Within the pilot limit",
        values,
        "SCOPE_DOCUMENT section 2",
    )
