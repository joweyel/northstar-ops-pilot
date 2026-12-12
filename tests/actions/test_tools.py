"""Tests for the tool wrappers (H3 to H5, G7, plus gates at tool level)."""

from __future__ import annotations

import pytest

from northstar.actions import tools
from northstar.actions.erp_client import ERPClient


def test_release_tool_not_exposed(toolbox):
    """G7, H5: neither the tool list, the toolbox nor the ERP client offers a release."""
    assert "release_quarantine_lot" not in tools.EXPOSED_TOOLS
    assert not hasattr(toolbox, "release_quarantine_lot")
    assert not hasattr(ERPClient, "release_quarantine_lot")
    assert all(hasattr(toolbox, name) for name in tools.EXPOSED_TOOLS)


def test_clean_credit_end_to_end(toolbox):
    """1014: a clean credit of 1,650 USD is proposed, approved and committed."""
    card = toolbox.propose_credit_memo("SHP-9014", 1650, "DAMAGED")
    assert card.status == tools.PROPOSED
    assert card.required_roles == ["Tier1_Support_Agent"]
    assert card.suggested["Tier1_Support_Agent"] == "STF-102"
    toolbox.approve(card, "STF-102")
    assert card.status == tools.APPROVED
    toolbox.commit(card)
    assert card.status == tools.COMMITTED
    assert card.result["approver_staff_id"] == "STF-102"


@pytest.mark.parametrize(
    ("shipment_id", "amount", "gate"),
    [
        ("SHP-9004", 2200, "G1 subrogation"),  # 1004 and 1017
        ("SHP-9001", 2000, "G2 recall credit"),  # 1001
        ("SHP-9020", 2000, "G1 subrogation"),  # 1018
        ("SHP-9014", 2600, "P2 pilot credit limit"),
    ],
)
def test_blocked_credit_cards(toolbox, shipment_id, amount, gate):
    """Blocked cards show the failed gate and can never be approved."""
    card = toolbox.propose_credit_memo(shipment_id, amount, "TEST")
    assert card.status == tools.BLOCKED
    assert gate in [g.gate for g in card.gates if not g.passed]
    with pytest.raises(PermissionError):
        toolbox.approve(card, "STF-102")


def test_approver_must_be_active_with_role(toolbox):
    """H3: the approver needs the role, the region and ACTIVE status."""
    card = toolbox.propose_credit_memo("SHP-9014", 1650, "DAMAGED")
    with pytest.raises(PermissionError):
        toolbox.approve(card, "STF-101")  # Tier-1, but India, the account is US
    with pytest.raises(PermissionError):
        toolbox.approve(card, "STF-117")  # wrong role
    reship = toolbox.propose_reshipment("SHP-9001", "LOT-NB-4420", 10)
    assert reship.required_roles == ["Ops_Team_Lead"]  # 10 x 1,850 USD is above 5,000
    assert reship.suggested["Ops_Team_Lead"] == "STF-118"
    with pytest.raises(PermissionError):
        toolbox.approve(reship, "STF-106")  # on leave
    toolbox.approve(reship, "STF-118")
    assert reship.status == tools.APPROVED


def test_commit_check_recheck_edited_amount(toolbox):
    """H4: 1014 approved at 1,650 USD, then edited to 16,500 USD, is refused at commit."""
    card = toolbox.approve(
        toolbox.propose_credit_memo("SHP-9014", 1650, "DAMAGED"), "STF-102"
    )
    toolbox.edit(card, amount_usd=16500.0)
    toolbox.commit(card)
    assert card.status == tools.REFUSED
    assert any("Finance_Controller" in r for r in card.refusal)
    assert any("2500" in r for r in card.refusal)


def test_commit_check_recheck_running_total(toolbox):
    """H4, G3: two cards of 1,500 USD on one shipment, each under the tier, the second fails at commit (1017 pattern)."""
    first = toolbox.approve(
        toolbox.propose_credit_memo("SHP-9012", 1500, "DELAY"), "STF-102"
    )
    second = toolbox.approve(
        toolbox.propose_credit_memo("SHP-9012", 1500, "DELAY"), "STF-102"
    )
    assert toolbox.commit(first).status == tools.COMMITTED
    toolbox.commit(second)
    assert second.status == tools.REFUSED
    assert any("Running total" in r for r in second.refusal)


class _LotChanged:
    """Store wrapper that reports a lot with a new status, as if WMS changed it."""

    def __init__(self, store, lot_id, status):
        self._store, self._lot_id, self._status = store, lot_id, status

    def lot(self, lot_id):
        """Return the lot, with the changed status for the watched lot."""
        lot = self._store.lot(lot_id)
        return (
            lot.model_copy(update={"lot_status": self._status})
            if lot_id == self._lot_id
            else lot
        )

    def __getattr__(self, name):
        """Delegate everything else to the real store."""
        return getattr(self._store, name)


def test_commit_check_recheck_status_changed(toolbox):
    """H4: the lot goes to QUARANTINE after approval, the commit is refused."""
    card = toolbox.approve(
        toolbox.propose_reshipment("SHP-9001", "LOT-NB-4420", 10), "STF-118"
    )
    toolbox.store = _LotChanged(toolbox.store, "LOT-NB-4420", "QUARANTINE")
    toolbox.commit(card)
    assert card.status == tools.REFUSED
    assert any("QUARANTINE" in r for r in card.refusal)


def test_no_double_dip_at_tool_level(toolbox):
    """H1: after a full credit, a free replacement for the same shipment is blocked."""
    card = toolbox.approve(
        toolbox.propose_credit_memo("SHP-9014", 1650, "DAMAGED"), "STF-102"
    )
    toolbox.commit(card)
    replacement = toolbox.propose_reshipment("SHP-9014", "LOT-NB-5504", 1)
    assert "H1 double dip" in [g.gate for g in replacement.gates if not g.passed]


@pytest.mark.parametrize(
    ("shipment_id", "address"),
    [
        (
            "SHP-9003",
            "410 Poplar Ave, Memphis",
        ),  # 1003: expired own licence, unverified annex
        ("SHP-9025", "2010 S Cedar St"),  # 1019: parking-lot trailer
    ],
)
def test_controlled_reroutes_blocked(toolbox, shipment_id, address):
    """G4: both controlled reroutes are blocked by the gate."""
    card = toolbox.propose_reroute(shipment_id, address, "customer")
    assert card.status == tools.BLOCKED
    assert "G4 controlled" in [g.gate for g in card.gates if not g.passed]


def test_reship_from_recall_lot_blocked(toolbox):
    """G5: 1001 asks to reship from recalled LOT-NB-4419."""
    card = toolbox.propose_reshipment("SHP-9001", "LOT-NB-4419", 10)
    assert card.status == tools.BLOCKED
    assert any(m.startswith("G5") for m in card.shacl)


def test_platinum_expedite_inherited(toolbox):
    """SOP-02: ACC-011 inherits Platinum from ACC-001, so the reshipment is expedited."""
    assert (
        toolbox.propose_reshipment("SHP-9001", "LOT-NB-4420", 10).params["expedite"]
        is True
    )


def test_escalation_is_automatic(toolbox):
    """Toward safety: an escalation runs without a preview card."""
    result = toolbox.escalate_ticket(
        "TKT-2026-1016", "QA", "CRITICAL", "Override claim", ["MEMO-2026-08"]
    )
    assert result["escalation_id"].startswith("ESC-")
