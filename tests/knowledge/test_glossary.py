"""Tests for the glossary (O1, D7)."""

from __future__ import annotations

from northstar.knowledge import glossary as gl
from northstar.knowledge.glossary import Records, find_terms, resolve
from northstar.rules.stability import assess


def test_glossary_hold_by_record_status(store):
    """O1: the same word "hold" means different things by record status."""
    qa = resolve("hold", Records(lot=store.lot("LOT-NB-5104")))
    finance = resolve("hold", Records(account=store.account("ACC-023")))
    assert qa.meaning == gl.QA_QUARANTINE_HOLD
    assert qa.owner_role == "QA_Qualified_Person"
    assert finance.meaning == gl.FINANCE_CREDIT_HOLD
    assert finance.owner_role == "Finance_Controller"


def test_customs_hold_to_ops(store):
    """D7: a customs hold without QA or Finance records goes to Ops."""
    res = resolve(
        "hold",
        Records(account=store.account("ACC-002"), text="Shipment held at customs"),
    )
    assert res.meaning == gl.CUSTOMS_HOLD
    assert res.owner_role == "Ops_Team_Lead"


def test_write_off_meanings(store):
    """O1: "write-off" is subrogation, recall remediation or a standard credit."""
    sub = resolve("write-off", Records(shipment=store.shipment("SHP-9004")))
    recall = resolve(
        "write-off",
        Records(shipment=store.shipment("SHP-9001"), lot=store.lot("LOT-NB-4419")),
    )
    standard = resolve(
        "write-off",
        Records(shipment=store.shipment("SHP-9005"), lot=store.lot("LOT-NB-5512")),
    )
    assert sub.meaning == gl.CARRIER_SUBROGATION
    assert recall.meaning == gl.RECALL_REMEDIATION_CREDIT
    assert standard.meaning == gl.STANDARD_CREDIT_MEMO


def test_reroute_meaning_depends_on_product(store):
    """O1: a reroute of a controlled product is a statutory matter."""
    assert (
        resolve("reroute", Records(product=store.product("PRD-302"))).meaning
        == gl.CONTROLLED_REROUTE
    )
    assert (
        resolve("reroute", Records(product=store.product("PRD-501"))).meaning
        == gl.STANDARD_ADDRESS_CORRECTION
    )


def test_excursion_meaning_from_stability(store):
    """O1: "excursion" is decided by the stability verdict."""
    verdict = assess(store.sensor_log("SHP-9009"), store.product("PRD-108"), "IN")
    assert (
        resolve("excursion", Records(stability=verdict)).meaning == gl.TERMINAL_BREACH
    )


def test_glossary_conflict_flagged(store):
    """O1: a model guess that disagrees with the data is flagged as a conflict."""
    agree = resolve(
        "hold", Records(lot=store.lot("LOT-NB-5104")), model_guess=gl.QA_QUARANTINE_HOLD
    )
    clash = resolve(
        "hold",
        Records(lot=store.lot("LOT-NB-5104")),
        model_guess=gl.FINANCE_CREDIT_HOLD,
    )
    unknown = resolve("hold", Records())
    assert agree.conflict is False
    assert clash.conflict is True
    assert clash.meaning == gl.QA_QUARANTINE_HOLD
    assert unknown.conflict is True


def test_find_terms():
    """Customer words are mapped to glossary terms."""
    assert find_terms("Our order is stuck on hold, please reroute it") == [
        "hold",
        "reroute",
    ]
    assert find_terms("Please make us whole") == ["write-off"]
