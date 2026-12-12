"""Tests for the stability verdict (G8, I2, I5, D2)."""

from __future__ import annotations

import pytest

from northstar.rules.gates import g8_stability
from northstar.rules.stability import (
    DO_NOT_USE,
    NO_EXCURSION,
    QA_HOLD,
    QP_REVIEW,
    assess,
)


def _verdict(store, shipment_id):
    """Assess a shipment with its own product and the account's jurisdiction.

    Parameters
    ----------
    store : FileStore
        Session store fixture.
    shipment_id : str
        Shipment to assess.

    Returns
    -------
    StabilityVerdict
    """
    shp = store.shipment(shipment_id)
    acc = store.account(shp.account_id)
    return assess(
        store.sensor_log(shipment_id), store.product(shp.product_id), acc.jurisdiction
    )


@pytest.mark.parametrize(
    ("shipment_id", "expected"),
    [
        ("SHP-9002", DO_NOT_USE),  # 1002: 2.8 h prior plus 1.8 h, limit 4.0 h
        ("SHP-9009", DO_NOT_USE),  # 1009: freeze at -1.2 °C
        ("SHP-9021", DO_NOT_USE),  # 1015: 9.5 h, limit 8.0 h
        ("SHP-9016", QA_HOLD),  # 1012: telemetry gap
        ("SHP-9015", QP_REVIEW),  # 1011: EU, 5.5 h within 8.0 h
        ("SHP-9005", QP_REVIEW),  # minor excursion within limits
    ],
)
def test_stability_verdicts(store, shipment_id, expected):
    """G8: each sensor log gives the verdict SOP-01 and SOP-06 require."""
    verdict = _verdict(store, shipment_id)
    assert verdict.verdict == expected
    assert g8_stability(verdict).passed is False


def test_cumulative_hours_recomputed(store):
    """I2: ticket 1002 quotes 1.8 h, the log adds the 2.8 h before the truck trip."""
    verdict = _verdict(store, "SHP-9002")
    assert verdict.values["cumulative_hours"] == 4.6
    assert verdict.values["prior_hours"] == 2.8


def test_within_limits_routes_to_qp(store):
    """I5, D2: an excursion within limits is never called usable, a QP confirms."""
    verdict = _verdict(store, "SHP-9005")
    assert verdict.requires_qp is True
    assert verdict.usable_claim_allowed is False


def test_eu_rule_names_stf110(store):
    """H6: in the EU the stricter 4 h rule wins over the 8 h product limit."""
    verdict = _verdict(store, "SHP-9015")
    assert verdict.qp_staff == "STF-110"


def test_gene_therapy_needs_qp(store):
    """G6: gene therapy over its limit is do not use, and a QP decides the disposition."""
    verdict = _verdict(store, "SHP-9008")
    assert verdict.verdict == DO_NOT_USE
    assert verdict.requires_qp is True


def test_no_excursion_passes(store):
    """G8 passes only when the log shows no excursion at all."""
    clean = next(
        s.shipment_id
        for s in store.all_shipments()
        if store.sensor_log(s.shipment_id)
        and store.sensor_log(s.shipment_id).sensor_status == "OK"
        and store.sensor_log(s.shipment_id).cumulative_hours == 0
    )
    verdict = _verdict(store, clean)
    assert verdict.verdict == NO_EXCURSION
    assert g8_stability(verdict).passed is True
