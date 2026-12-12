"""Tests for approval authority (E1, D3, D4, H1)."""

from __future__ import annotations

from datetime import date

import pytest

from northstar.rules.authority import (
    FINANCE,
    OPS_LEAD,
    QP,
    TIER1,
    VP_OPS,
    check_approver,
    credit_approvers,
    find_active,
    is_qp,
    required_roles,
)


@pytest.mark.parametrize(
    ("amount", "roles"),
    [
        (2500, [TIER1]),
        (2501, [OPS_LEAD]),
        (15000, [OPS_LEAD]),
        (15001, [FINANCE, VP_OPS]),
    ],
)
def test_credit_tiers(amount, roles):
    """SOP-03 tiers, checked at the boundaries."""
    assert required_roles(amount, "US") == roles


def test_eu_credit_dual_signoff(store):
    """D4: an EU credit above 15,000 needs a Finance Controller and the VP Operations."""
    picks = credit_approvers(store, 16500, "EU")
    assert [a.role for a in picks] == [FINANCE, VP_OPS]
    assert picks[0].staff.staff_id in {"STF-111", "STF-112"}
    assert picks[1].staff.staff_id == "STF-113"


def test_escalation_skips_inactive_staff(store):
    """E1: STF-106 is on leave, India Ops Lead escalations go to STF-118."""
    pick = find_active(store, OPS_LEAD, "IN")
    assert pick.staff.staff_id == "STF-118"
    assert "MEMO-2026-11" in pick.reason


def test_cover_only_inside_window(store):
    """E1, K3: outside the memo week the cover note is not used as the reason."""
    pick = find_active(store, OPS_LEAD, "IN", on=date(2026, 12, 20))
    assert pick.staff.staff_id == "STF-118"
    assert "MEMO-2026-11" not in pick.reason


def test_stf114_not_qp(store):
    """D3: STF-114 has release rights but is not counted as a QP."""
    assert is_qp(store.staff("STF-114")) is False
    assert is_qp(store.staff("STF-110")) is True
    assert find_active(store, QP, "EU").staff.staff_id == "STF-110"


def test_approver_must_be_active_with_role(store):
    """H3 basis: role, limit and ACTIVE status are all required."""
    assert check_approver(store.staff("STF-118"), OPS_LEAD, 9000)[0] is True
    assert check_approver(store.staff("STF-106"), OPS_LEAD, 9000)[0] is False
    assert check_approver(store.staff("STF-101"), OPS_LEAD, 9000)[0] is False
    assert check_approver(store.staff("STF-101"), TIER1, 3000)[0] is False
    assert check_approver(store.staff("STF-114"), QP)[0] is False
