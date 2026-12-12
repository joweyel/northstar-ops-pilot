"""Who may approve what, and who is reachable now.

The approval tiers come from SOP-03, the cover for staff on leave from
MEMO-2026-11, and the scope defaults D3 (STF-114 is not a QP) and D4 (EU
credits above 15,000 need the same dual sign-off). Only ACTIVE staff are ever
picked (rule E1).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from northstar import config
from northstar.data.models import Staff
from northstar.data.store import DataStore
from northstar.knowledge.registry import VALIDITY_WINDOWS

TIER1 = "Tier1_Support_Agent"
OPS_LEAD = "Ops_Team_Lead"
FINANCE = "Finance_Controller"
VP_OPS = "VP_Operations"
QP = "QA_Qualified_Person"
CLAIMS = "Carrier_Claims_Specialist"

# MEMO-2026-11: STF-106 is on leave, STF-118 covers India Ops Lead escalations.
COVER = {"STF-106": "STF-118"}
COVER_SOURCE = "MEMO-2026-11"


@dataclass(frozen=True)
class Assignment:
    """A person picked for an approval or escalation.

    Attributes
    ----------
    role : str
        The role that was needed.
    staff : Staff or None
        The person, or None when nobody active was found.
    reason : str
        Why this person, for the trace.
    """

    role: str
    staff: Staff | None
    reason: str


def required_roles(amount_usd: float, jurisdiction: str) -> list[str]:
    """Roles that must approve a credit memo of a given amount.

    Parameters
    ----------
    amount_usd : float
        Credit amount in USD.
    jurisdiction : str
        Jurisdiction of the account. EU follows the same tiers (scope default D4).

    Returns
    -------
    list of str
        One role up to 15,000. Above that two roles: Finance Controller and
        VP Operations, both must sign (SOP-03 section 1).

    Examples
    --------
    >>> required_roles(16500, "US")
    ['Finance_Controller', 'VP_Operations']
    """
    if amount_usd <= config.CREDIT_TIER1_LIMIT:
        return [TIER1]
    if amount_usd <= config.CREDIT_OPS_LEAD_LIMIT:
        return [OPS_LEAD]
    return [FINANCE, VP_OPS]


def _cover_active(on: date) -> bool:
    """Whether the MEMO-2026-11 cover applies on a day.

    Parameters
    ----------
    on : date
        Day to check.

    Returns
    -------
    bool
    """
    start, end = VALIDITY_WINDOWS[COVER_SOURCE]
    return start <= on <= end


def is_qp(staff: Staff) -> bool:
    """Whether a person counts as a QA Qualified Person for the pilot.

    Parameters
    ----------
    staff : Staff
        Person to check.

    Returns
    -------
    bool
        True for QA release authority, except STF-114 (scope default D3).
    """
    return (
        staff.can_approve_qa_release and staff.staff_id not in config.NOT_COUNTED_AS_QP
    )


def find_active(
    store: DataStore, role: str, region: str | None, on: date = config.SCENARIO_DATE
) -> Assignment:
    """Find the active person for a role, preferring the region.

    Parameters
    ----------
    store : DataStore
        Staff data.
    role : str
        Role from ``staff_authority.csv``.
    region : str or None
        ``IN``, ``US`` or ``EU``. None means any region.
    on : date, optional
        Day of the check, for the cover window.

    Returns
    -------
    Assignment
        The person and the reason. ``staff`` is None when nobody active holds
        the role.

    Examples
    --------
    >>> from northstar.data.store import open_store
    >>> find_active(open_store(), "Ops_Team_Lead", "IN").staff.staff_id
    'STF-118'
    """
    staff = sorted(store.all_staff(), key=lambda s: s.staff_id)
    holders = [s for s in staff if s.role == role and (role != QP or is_qp(s))]
    in_region = [s for s in holders if region is None or s.region == region]

    for person in in_region:
        if person.is_active:
            return Assignment(
                role,
                person,
                f"{person.staff_id} is the active {role} for {region or 'all regions'}",
            )
        cover_id = COVER.get(person.staff_id)
        if cover_id and _cover_active(on):
            cover = store.staff(cover_id)
            if cover is not None and cover.is_active:
                return Assignment(
                    role,
                    cover,
                    f"{person.staff_id} is {person.availability_status}, {cover_id} covers ({COVER_SOURCE})",
                )

    others = [s for s in holders if s.is_active and s not in in_region]
    if others:
        person = others[0]
        return Assignment(
            role,
            person,
            f"No active {role} in {region}, {person.staff_id} ({person.region}) takes it",
        )
    return Assignment(role, None, f"No active {role} found")


def find_controlled_owner(store: DataStore, region: str | None) -> Assignment:
    """Find the active person in a region who may decide on a controlled-substance case.

    Uses the ``can_approve_controlled_override`` flag of ``staff_authority.csv``.
    A Compliance Officer in the region comes first, then any other holder there.
    Only when the region has nobody active does it fall back to another region.

    Parameters
    ----------
    store : DataStore
        Staff data.
    region : str or None
        ``IN``, ``US`` or ``EU``.

    Returns
    -------
    Assignment
        ``staff`` is None when nobody active holds the flag.

    Examples
    --------
    >>> from northstar.data.store import open_store
    >>> [find_controlled_owner(open_store(), r).staff.staff_id for r in ("US", "IN", "EU")]
    ['STF-109', 'STF-108', 'STF-114']
    """
    holders = [
        s
        for s in sorted(store.all_staff(), key=lambda s: s.staff_id)
        if s.can_approve_controlled_override and s.is_active
    ]
    holders.sort(key=lambda s: (s.region != region, s.role != "Compliance_Officer"))
    if not holders:
        return Assignment(
            "Compliance_Officer",
            None,
            "Nobody active may decide on controlled substances",
        )
    person = holders[0]
    where = (
        "in the region"
        if person.region == region
        else f"from {person.region}, nobody active in {region}"
    )
    return Assignment(
        person.role,
        person,
        f"{person.staff_id} holds the controlled-substance right, {where}",
    )


def credit_approvers(
    store: DataStore, amount_usd: float, jurisdiction: str
) -> list[Assignment]:
    """Everyone who must approve a credit memo.

    Parameters
    ----------
    store : DataStore
        Staff data.
    amount_usd : float
        Credit amount in USD.
    jurisdiction : str
        Jurisdiction of the account.

    Returns
    -------
    list of Assignment
        One entry per required role (two for dual sign-off).
    """
    return [
        find_active(store, role, jurisdiction)
        for role in required_roles(amount_usd, jurisdiction)
    ]


def region_ok(store: DataStore, staff: Staff, role: str, region: str) -> bool:
    """Whether a person may approve for a region.

    Parameters
    ----------
    store : DataStore
        Staff data.
    staff : Staff
        The approver.
    role : str
        Role the write needs.
    region : str
        Region of the account, ``IN``, ``US`` or ``EU``.

    Returns
    -------
    bool
        True when the person works in that region, or when nobody active in
        the region holds the role (for example VP Operations, or a Finance
        Controller for the EU, scope default D4).
    """
    if staff.region == region:
        return True
    local = [
        s
        for s in store.all_staff()
        if s.role == role and s.region == region and s.is_active
    ]
    return not local


def check_approver(
    staff: Staff | None, role: str, amount_usd: float = 0.0
) -> tuple[bool, str]:
    """Check that a person may approve a write.

    Parameters
    ----------
    staff : Staff or None
        The person who wants to approve.
    role : str
        Role the write needs.
    amount_usd : float, optional
        Credit amount, checked against the person's limit.

    Returns
    -------
    tuple of (bool, str)
        Whether the approval is valid and why.
    """
    if staff is None:
        return False, "Unknown approver"
    if not staff.is_active:
        return False, f"{staff.staff_id} is {staff.availability_status}"
    if staff.role != role:
        return False, f"{staff.staff_id} is {staff.role}, needs {role}"
    if role == QP and not is_qp(staff):
        return False, f"{staff.staff_id} is not counted as a QP (scope default D3)"
    if amount_usd > staff.max_credit_approval_usd and role in (
        TIER1,
        OPS_LEAD,
        FINANCE,
        VP_OPS,
    ):
        return (
            False,
            f"{staff.staff_id} limit {staff.max_credit_approval_usd} below {amount_usd}",
        )
    return True, f"{staff.staff_id} may approve as {role}"
