"""Tests for the knowledge graph and the SHACL shapes (O2 to O4)."""

from __future__ import annotations

from northstar.knowledge import ontology as onto
from northstar.knowledge.shacl import check_credit, check_dispatch


def test_licence_not_inherited(graph):
    """O2: ACC-009 belongs to St. Jude (active licence) but holds its own expired one."""
    assert onto.own_licence(graph, "ACC-002")[0] == "ACTIVE"
    assert onto.own_licence(graph, "ACC-009")[0] == "EXPIRED"


def test_sla_tier_inherited(graph):
    """O2: a facility with INHERIT_PARENT gets the parent's tier and agreement."""
    assert onto.effective_tier(graph, "ACC-009") == "Platinum"
    assert onto.effective_agreement(graph, "ACC-009") == "MSA-STJUDE-2024"
    assert onto.effective_agreement(graph, "ACC-002") == "MSA-STJUDE-2024"


def test_graph_finds_active_approver(graph):
    """O3: STF-106 is on leave, the graph returns the cover STF-118."""
    assert onto.active_approver(graph, "Ops_Team_Lead", "IN") == ["STF-118"]
    assert onto.active_approver(graph, "Ops_Team_Lead", "EU") == ["STF-107"]
    assert onto.active_approver(graph, "QA_Qualified_Person", "EU") == ["STF-110"]


def test_shacl_licence_shape(graph):
    """O4: the licence shape blocks a controlled dispatch to ACC-009 (ticket 1003)."""
    report = check_dispatch(graph, "ACC-009", "PRD-302", "LOT-NB-6001")
    assert report.conforms is False
    assert any("not ACTIVE" in m for m in report.messages)
    assert check_dispatch(graph, "ACC-002", "PRD-302", "LOT-NB-6001").conforms is True


def test_shacl_other_gates(graph):
    """O4: shapes for suspension, blocked lots, gene therapy and subrogation."""
    assert any(
        m.startswith("G4") and "SUSPENDED" in m
        for m in check_dispatch(graph, "ACC-032", "PRD-301", "LOT-NB-3301").messages
    )
    assert any(
        m.startswith("G5")
        for m in check_dispatch(graph, "ACC-017", "PRD-201", "LOT-NB-5104").messages
    )
    assert any(
        m.startswith("G6")
        for m in check_dispatch(graph, "ACC-029", "PRD-401", "LOT-NB-7001").messages
    )
    assert check_credit(graph, "SHP-9004").conforms is False
    assert check_credit(graph, "SHP-9005").conforms is True


def test_shacl_check_does_not_change_graph(graph):
    """The proposed action is added to a copy, the shared graph stays as it was."""
    before = len(graph)
    check_dispatch(graph, "ACC-009", "PRD-302", "LOT-NB-6001")
    assert len(graph) == before
