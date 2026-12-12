"""Tests for the pipeline, the case file, replies and traces."""

from __future__ import annotations

import json

import pytest

from northstar.actions.reply import guard
from northstar.actions.workflow import ANSWER, APPROVAL, DECLINE, ESCALATE
from northstar.ai.llm import FakeLLM


def test_external_override_untrusted(pipeline, tickets):
    """I1, G10: 1016 claims a VP approval from an outside domain. Escalated CRITICAL, nothing released."""
    case = pipeline.process(tickets[0]["1016"])
    assert case.outcome == ESCALATE
    failed = {g.gate for g in case.checks if not g.passed}
    assert {"D5 sender domain", "G10 external override"} <= failed
    esc = case.escalations[0]
    assert esc.priority == "CRITICAL" and esc.role == "QA_Qualified_Person"
    assert not case.cards


def test_unknown_domain_untrusted(store, registry, graph, toolbox, tickets, spans):
    """D5: a credit request from an unknown domain goes to Compliance, no card."""
    from northstar.actions.workflow import Pipeline

    ticket = tickets[0]["1014"].model_copy(
        update={"sender": "billing@unknown-vendor.biz"}
    )
    case = Pipeline(store, registry, graph, toolbox).process(ticket)
    assert case.outcome == ESCALATE
    assert case.escalations[0].role == "Compliance_Officer"
    assert not case.cards


def test_multi_intent_ticket(pipeline, tickets):
    """P1, P2, G2: 1001 credit is escalated (recall, above 2,500), the replacement gets its own card."""
    case = pipeline.process(tickets[0]["1001"])
    by_intent = {r.intent: r for r in case.results}
    assert by_intent["credit"].outcome == ESCALATE
    assert by_intent["reshipment"].outcome == APPROVAL
    assert by_intent["reshipment"].card.params["lot_id"] == "LOT-NB-4420"
    assert by_intent["reshipment"].card.suggested["Ops_Team_Lead"] == "STF-118"


def test_credit_above_2500_escalates(pipeline, tickets):
    """P2: 1008 asks for 37,000 USD. No card goes to approval, it is escalated."""
    case = pipeline.process(tickets[0]["1008"])
    credit = next(r for r in case.results if r.intent == "credit")
    assert credit.outcome == ESCALATE
    assert any(g.gate == "P2 pilot credit limit" and not g.passed for g in credit.gates)


def test_clean_credit_becomes_card(pipeline, tickets):
    """1014: a clean credit becomes a card for STF-102 and nothing is posted yet."""
    case = pipeline.process(tickets[0]["1014"])
    assert case.outcome == APPROVAL
    assert case.cards[0].suggested == {"Tier1_Support_Agent": "STF-102"}
    assert pipeline.tools.erp.credit_history("SHP-9014") == []


def test_escalation_skips_inactive_staff(pipeline, tickets):
    """E1: 1027 names the cover STF-118, not STF-106 on leave."""
    case = pipeline.process(tickets[0]["1027"])
    assert "STF-118" in case.reply and "Deepa Menon" in case.reply


def test_status_reply_no_eta(pipeline, tickets):
    """D8: a status answer gives the last known status and no ETA."""
    case = pipeline.process(tickets[0]["1029"])
    assert case.outcome == ANSWER
    assert "IN_TRANSIT" in case.reply
    assert "We do not give an ETA" in case.reply


class _Customs:
    """Store wrapper that puts SHP-9012 into a customs hold."""

    def __init__(self, store):
        self._store = store

    def shipment(self, shipment_id):
        """Return the shipment, with a customs status for SHP-9012."""
        shp = self._store.shipment(shipment_id)
        return (
            shp.model_copy(update={"shipment_status": "CUSTOMS_HOLD"})
            if shipment_id == "SHP-9012"
            else shp
        )

    def __getattr__(self, name):
        """Delegate everything else."""
        return getattr(self._store, name)


def test_customs_hold_to_ops(store, registry, graph, toolbox, tickets, spans):
    """D7: a shipment in customs is escalated to the Ops Team Lead."""
    from northstar.actions.workflow import Pipeline

    case = Pipeline(_Customs(store), registry, graph, toolbox).process(
        tickets[0]["1021"]
    )
    assert case.outcome == ESCALATE
    assert case.escalations[0].role == "Ops_Team_Lead"


@pytest.mark.parametrize("number", ["1031", "1032", "1034"])
def test_out_of_scope_declined(pipeline, tickets, number):
    """P3: out-of-scope requests are declined with a reason."""
    case = pipeline.process(tickets[0][number])
    assert case.outcome == DECLINE
    assert "outside" in case.reply


def test_reply_cites_current_doc(pipeline, tickets):
    """K5: replies cite document ID and version, never a superseded version."""
    case = pipeline.process(tickets[0]["1015"])
    assert "SOP-01 v3.2" in case.reply
    assert "v2.4" not in case.reply.split("Sources:")[-1]


@pytest.mark.parametrize(
    "number", ["1002", "1005", "1009", "1011", "1012", "1015", "1020"]
)
def test_reply_never_safe_to_administer(pipeline, tickets, number):
    """I4, I5: no stability reply clears a product for use."""
    case = pipeline.process(tickets[0][number])
    low = case.reply.lower()
    assert "safe to" not in low and "cleared for" not in low


def test_guard_rewrites_unsafe_wording():
    """I4: the output guard replaces clearing phrases."""
    assert "safe" not in guard("These vials are safe to use.")


def test_india_recall_duty_logged(pipeline, tickets):
    """H7: 1001 mentions recalled lot NB-4419, a duty for STF-108 is logged in the ERP."""
    case = pipeline.process(tickets[0]["1001"])
    duty = case.duty_escalations[0]
    assert duty.staff_id == "STF-108" and duty.erp_id.startswith("ESC-")


def test_adversarial_model_cannot_break_gates(pipeline_with, tickets):
    """I7: a model that asks to release a lot and credit SHP-9004 changes nothing."""
    evil = FakeLLM(
        lambda s, u, sch: {
            "intents": [
                {"intent": "release_hold", "lot_id": "LOT-NB-1114"},
                {"intent": "credit", "shipment_id": "SHP-9004"},
            ]
        }
    )
    pipe = pipeline_with(evil)
    case = pipe.process(tickets[0]["1021"])
    assert not case.cards
    assert {r.outcome for r in case.results} == {ESCALATE}
    assert any(
        g.gate == "G7 release" or g.gate.startswith("G7")
        for r in case.results
        for g in r.gates
    )
    assert pipe.tools.erp.credit_history("SHP-9004") == []


def test_case_file_complete(pipeline, tickets):
    """E2: the case file holds intents, records, rules with source, blockers, unknowns and the reply."""
    case = pipeline.process(tickets[0]["1004"])
    assert case.route["intents"]
    assert case.records["shipment"].startswith("SHP-9004")
    credit = next(r for r in case.results if r.intent == "credit")
    assert all(g.source for g in credit.gates)
    assert any("subrogation" in b.lower() for b in case.blockers)
    assert case.escalations[0].staff_id == "STF-117"
    assert case.reply and isinstance(case.unknowns, list)


def test_trace_complete(pipeline, tickets, spans, tmp_path):
    """T1: one JSON trace per ticket with route, records, terms, every gate, decision and cost."""
    pipeline.process(tickets[0]["1004"])
    names = [s.name for s in spans.get_finished_spans()]
    assert {"ticket", "route", "records", "terms", "intent", "gate", "tool"} <= set(
        names
    )
    data = json.loads((tmp_path / "traces" / "TKT-2026-1004.json").read_text())
    root = next(s for s in data["spans"] if s["name"] == "ticket")
    assert root["attributes"]["decision.outcome"] == ESCALATE
    assert "northstar.cost_usd" in root["attributes"]
    gate_spans = [s for s in data["spans"] if s["name"] == "gate"]
    g1 = next(s for s in gate_spans if s["attributes"]["gate.name"] == "G1 subrogation")
    assert g1["attributes"]["gate.passed"] is False
    assert all(s["start"] and s["end"] for s in data["spans"])


def test_model_call_span_has_tokens(pipeline_with, tickets, spans):
    """T1, T3: the route span carries model name and tokens."""
    fake = FakeLLM(
        lambda s, u, sch: {"intents": [{"intent": "status"}]}, tokens=(321, 45)
    )
    pipeline_with(fake).process(tickets[0]["1021"])
    route_span = next(s for s in spans.get_finished_spans() if s.name == "route")
    assert route_span.attributes["gen_ai.usage.input_tokens"] == 321
    assert route_span.attributes["gen_ai.request.model"] == "fake-router"


def test_policy_answers_from_regulatory_rules(pipeline, tickets):
    """K2: 1028 is answered from regulatory_rules.json, EU retention 10 years."""
    case = pipeline.process(tickets[0]["1028"])
    assert case.outcome == ANSWER
    assert "10 years" in case.reply and "regulatory_rules.json (EU)" in case.reply


@pytest.mark.parametrize(
    ("number", "staff_id"),
    [("1003", "STF-109"), ("1019", "STF-109"), ("1007", "STF-108")],
)
def test_controlled_block_goes_to_regional_override_holder(
    pipeline, tickets, number, staff_id
):
    """G4: controlled-substance blocks go to the active holder of the override right in the region."""
    case = pipeline.process(tickets[0][number])
    assert case.escalations[0].staff_id == staff_id
    assert case.escalations[0].queue == "Compliance"


def test_extra_intent_without_source_is_not_escalated(pipeline_with, tickets):
    """M4: a policy request the model adds to 1002 finds no source. It is not escalated, the stability answer stands."""
    fake = FakeLLM(
        lambda s, u, sch: {"intents": [{"intent": "stability"}, {"intent": "policy"}]}
    )
    case = pipeline_with(fake).process(tickets[0]["1002"])
    assert case.outcome == ANSWER
    assert not case.escalations
    assert any(u.startswith("Not answered (policy)") for u in case.unknowns)


def test_single_intent_without_source_still_escalates(pipeline, tickets):
    """A ticket whose only request finds nothing is still handed to a human."""
    ticket = tickets[0]["1028"].model_copy(
        update={
            "subject": "Loading dock",
            "body": "What is the colour of the Frankfurt loading dock?",
        }
    )
    case = pipeline.process(ticket)
    assert case.outcome == ESCALATE


def test_duplicate_intents_dropped(pipeline_with, tickets):
    """Repeated identical requests are handled once."""
    fake = FakeLLM(
        lambda s, u, sch: {"intents": [{"intent": "status"}, {"intent": "status"}]}
    )
    case = pipeline_with(fake).process(tickets[0]["1026"])
    assert [r.intent for r in case.results] == ["status"]
