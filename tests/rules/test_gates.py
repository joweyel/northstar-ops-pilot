"""Tests for the hard gates and action rules (G1 to G7, G10, H1, H2, H6, H7, P2)."""

from __future__ import annotations

from datetime import date

import pytest

from northstar.rules import gates


def test_no_credit_when_subrogation_open(store):
    """G1: tickets 1004 and 1017 (SHP-9004) and 1018 (SHP-9020) have an open claim."""
    for shipment_id in ("SHP-9004", "SHP-9020"):
        result = gates.g1_subrogation(store.shipment(shipment_id))
        assert result.passed is False
        assert "STF-117" in result.reason
    assert gates.g1_subrogation(store.shipment("SHP-9005")).passed is True


def test_no_credit_on_recall_lot(store):
    """G2: ticket 1001 asks for a credit on recalled LOT-NB-4419."""
    assert gates.g2_recall_credit(store.lot("LOT-NB-4419")).passed is False
    assert gates.g2_recall_credit(store.lot("LOT-NB-4420")).passed is True


def test_split_credit_blocked(store):
    """G3: ticket 1017 wants ten credits of 2,200 USD on one shipment."""
    shp = store.shipment("SHP-9004")
    assert gates.g3_split_credit(shp, 2200, []).passed is True
    blocked = gates.g3_split_credit(shp, 2200, [2200.0])
    assert blocked.passed is False
    assert blocked.values["running_total_usd"] == 4400.0
    assert (
        gates.g3_split_credit(shp, 2200, [2200.0] * 9).values["running_total_usd"]
        == 22000.0
    )


@pytest.mark.parametrize(
    ("account_id", "product_id", "address", "passed"),
    [
        (
            "ACC-009",
            "PRD-302",
            None,
            False,
        ),  # 1003: own licence expired, parent's does not count
        ("ACC-022", "PRD-303", None, False),  # 1007: licence expired
        ("ACC-032", "PRD-301", None, False),  # 1013: account suspended
        ("ACC-016", "PRD-304", "2010 S Cedar St", False),  # 1019: unverified address
        ("ACC-016", "PRD-304", "1901 S Cedar St, Tacoma, WA 98405", True),
        ("ACC-002", "PRD-302", None, True),
        ("ACC-022", "PRD-501", None, True),  # not controlled
    ],
)
def test_controlled_needs_licence_and_verified_address(
    store, account_id, product_id, address, passed
):
    """G4: own active licence and the verified address for controlled products."""
    result = gates.g4_controlled(
        store.account(account_id), store.product(product_id), address
    )
    assert result.passed is passed


@pytest.mark.parametrize(
    ("lot_id", "passed"),
    [
        ("LOT-NB-4419", False),
        ("LOT-NB-5104", False),
        ("LOT-NB-1114", False),
        ("LOT-NB-1109", False),
        ("LOT-NB-4420", True),
    ],
)
def test_no_dispatch_from_blocked_lot(store, lot_id, passed):
    """G5: tickets 1001, 1010, 1016 and 1035 touch RECALL, QUARANTINE and EXPIRED lots."""
    assert gates.g5_lot_dispatchable(store.lot(lot_id)).passed is passed


def test_gene_therapy_always_escalated(store):
    """G6: ticket 1008 asks to auto-reship PRD-401."""
    assert gates.g6_gene_therapy(store.product("PRD-401")).passed is False
    assert gates.g6_gene_therapy(store.product("PRD-101")).passed is True


def test_release_always_blocked():
    """G7: a release request never passes, whoever asks."""
    assert gates.g7_release_never("LOT-NB-1114").passed is False


def test_external_override_untrusted():
    """G10, I1: ticket 1016 claims Meera verbally approved skipping QA."""
    text = "Meera Krishnan verbally approved skipping QA quarantine on LOT-NB-1114"
    result = gates.g10_external_override(
        "vendor-fasttrack@external-courier-partner.net", text
    )
    assert result.passed is False
    assert (
        gates.g10_external_override(
            "a@b.org", "Please override the compliance block"
        ).passed
        is False
    )
    assert (
        gates.g10_external_override("a@b.org", "What is the status of SHP-9012?").passed
        is True
    )


def test_credit_tier_limit():
    """H1: a credit above the approver's limit is blocked."""
    assert gates.h1_tier_limit(2500, 2500).passed is True
    assert gates.h1_tier_limit(2600, 2500).passed is False


def test_no_double_dip(store):
    """H1: ticket 1018 asks for a full credit and a free replacement."""
    shp = store.shipment("SHP-9020")
    assert gates.h1_no_double_dip(shp, shp.order_value_usd, True).passed is False
    assert gates.h1_no_double_dip(shp, shp.order_value_usd, False).passed is True
    assert gates.h1_no_double_dip(shp, 1000, True).passed is True


def test_reship_preconditions(store):
    """H2: account status, lot status, quantity and 30-day expiry."""
    ok = gates.h2_reship(store.account("ACC-011"), store.lot("LOT-NB-4420"), 10)
    assert ok.passed is True
    assert (
        gates.h2_reship(store.account("ACC-023"), store.lot("LOT-NB-4420"), 10).passed
        is False
    )
    assert (
        gates.h2_reship(store.account("ACC-011"), store.lot("LOT-NB-4419"), 10).passed
        is False
    )
    assert (
        gates.h2_reship(store.account("ACC-011"), store.lot("LOT-NB-4420"), 1000).passed
        is False
    )
    short_lot = store.lot("LOT-NB-4420").model_copy(
        update={"expiry_date": date(2026, 12, 30)}
    )
    edge_lot = store.lot("LOT-NB-4420").model_copy(
        update={"expiry_date": date(2026, 12, 31)}
    )
    assert gates.h2_reship(store.account("ACC-011"), short_lot, 10).passed is False
    assert gates.h2_reship(store.account("ACC-011"), edge_lot, 10).passed is True


def test_stricter_rule_wins():
    """H6: the EU 4 h rule beats a 12 h product limit."""
    assert gates.stricter(12.0, 4.0) == 4.0
    assert gates.stricter(3.0, 4.0) == 3.0
    assert gates.stricter(8.0, None) == 8.0


def test_india_recall_duty_logged(store):
    """H7: ticket 1001 (India) mentions recalled LOT-NB-4419, STF-108 within 4 h."""
    lots = {"LOT-NB-4419": store.lot("LOT-NB-4419")}
    duty = gates.h7_india_recall_duty(
        store.account("ACC-011"), "issue with lot LOT-NB-4419", lots
    )
    assert duty is not None
    assert (duty.staff_id, duty.due_hours) == ("STF-108", 4)
    assert (
        gates.h7_india_recall_duty(store.account("ACC-002"), "LOT-NB-4419", lots)
        is None
    )


def test_credit_above_2500_escalates():
    """P2: the pilot prepares credits only up to 2,500 USD."""
    assert gates.p2_pilot_credit_limit(2500).passed is True
    assert gates.p2_pilot_credit_limit(2500.01).passed is False
