"""Tests for the data layer: typed records and the store factory."""

from __future__ import annotations

import pytest

from northstar import config
from northstar.data.store import open_store


def test_open_store_loads_all_tables(store):
    """All exported tables load with the expected row counts."""
    assert len(store.all_accounts()) == 35
    assert len(store.all_lots()) == 48
    assert len(store.all_products()) == 28
    assert len(store.all_shipments()) == 60
    assert len(store.all_staff()) == 18
    assert len(store.incidents()) == 12


def test_csv_strings_become_types(store):
    """Booleans, empty cells and dates are parsed from the CSV strings."""
    assert store.shipment("SHP-9004").subrogation_open is True
    assert store.shipment("SHP-9005").subrogation_open is False
    assert store.product("PRD-302").is_controlled is True
    assert store.account("ACC-001").parent_account_id is None
    assert store.account("ACC-009").licence_expiry.isoformat() == "2026-11-18"


def test_unknown_id_returns_none(store):
    """Unknown IDs give None, the caller decides what that means."""
    assert store.shipment("SHP-0000") is None


@pytest.mark.parametrize("url", ["sqlite:///erp.db", "postgresql://host/db"])
def test_database_urls_are_phase_2(url):
    """Database stores are reserved for Phase 2."""
    with pytest.raises(NotImplementedError):
        open_store(url)


@pytest.mark.parametrize("url", ["mongodb://host/db", "/no/such/folder"])
def test_unknown_store_url_fails_fast(url):
    """Unknown schemes and missing folders raise a clear error."""
    with pytest.raises(ValueError):
        open_store(url)


def test_scenario_date_is_fixed():
    """D9: all date checks use the scenario date 2026-12-01."""
    assert config.SCENARIO_DATE.isoformat() == "2026-12-01"
