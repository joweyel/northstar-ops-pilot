"""Tests for the document registry (K1 to K3, G9)."""

from __future__ import annotations

from datetime import date

from northstar.knowledge.registry import ARCHIVED, CURRENT, SUPERSEDED
from northstar.rules.gates import g9_document_current


def test_registry_reads_headers(registry):
    """K1: ID, version, status and date come from the file headers."""
    by_citation = {d.citation: d for d in registry.documents}
    assert by_citation["SOP-03 v4.0"].status == CURRENT
    assert by_citation["SOP-03 v4.0"].effective_date == date(2026, 10, 1)
    assert by_citation["SOP-01 v2.4"].status == SUPERSEDED
    assert by_citation["MEMO-2026-06"].status == ARCHIVED
    assert len(registry.documents) == 14


def test_registry_excludes_stale_docs(registry):
    """K1, G9: superseded and archived documents are never retrievable."""
    citable = {d.citation for d in registry.retrievable()}
    assert "SOP-01 v3.2" in citable
    assert "SOP-01 v2.4" not in citable
    assert "MEMO-2026-06" not in citable
    assert registry.get("SOP-01").version == "3.2"
    stale = next(d for d in registry.documents if d.citation == "SOP-01 v2.4")
    assert g9_document_current(stale).passed is False
    assert g9_document_current(registry.get("SOP-01")).passed is True


def test_search_filters_by_jurisdiction(registry):
    """K2: the regional addendum is found for EU and IN, never for US."""
    eu = [
        d.doc_id
        for d in registry.search(
            "excursion qualified person", jurisdiction="EU", limit=10
        )
    ]
    us = [
        d.doc_id
        for d in registry.search(
            "excursion qualified person", jurisdiction="US", limit=10
        )
    ]
    assert "SOP-06" in eu
    assert "SOP-06" not in us


def test_search_filters_by_topic(registry):
    """K2: the metadata filter runs before the keyword score."""
    hits = registry.search("subrogation credit", topic="credit")
    assert hits[0].citation == "SOP-03 v4.0"
    assert all("credit" in d.topics for d in hits)
    assert "MEMO-2026-06" not in {d.doc_id for d in hits}


def test_memo_validity_window(registry):
    """K3: MEMO-2026-11 applies only in the week of Dec 1, 2026."""
    assert registry.get("MEMO-2026-11", on=date(2026, 12, 1)) is not None
    assert registry.get("MEMO-2026-11", on=date(2026, 12, 7)) is not None
    assert registry.get("MEMO-2026-11", on=date(2026, 12, 10)) is None
    memo = next(d for d in registry.documents if d.doc_id == "MEMO-2026-11")
    assert g9_document_current(memo, on=date(2026, 12, 10)).passed is False
