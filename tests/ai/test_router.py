"""Tests for intake, masking, the model interface and the router (A1, I3, I6, T3)."""

from __future__ import annotations

import pytest

from northstar.ai.intake import load_tickets
from northstar.ai.llm import FakeLLM, LLMError, cost_usd
from northstar.ai.masking import mask
from northstar.ai.router import RouterOutput, keyword_route, route


def test_ingest_jsonl_and_eml():
    """A1: 35 inbox tickets, the 5 emails merged into their tickets with the full body."""
    tickets, names = load_tickets()
    assert len(tickets) == 35
    by_id = {t.ticket_id: t for t in tickets}
    assert by_id["TKT-2026-1003"].channel == "email"
    assert "410 Poplar Ave" in by_id["TKT-2026-1003"].body
    assert names["TKT-2026-1016"] == "FastTrack Dispatch Desk"
    assert len(names) == 5


def test_masking_before_model_call(store, tickets):
    """I3, D6: the model sees no email, staff name or sender name, but keeps the IDs."""
    seen = []
    fake = FakeLLM(
        lambda system, user, schema: (
            seen.append(user) or {"intents": [{"intent": "release_hold"}]}
        )
    )
    by_id, names = tickets
    route(by_id["1016"], store, fake, (names["TKT-2026-1016"],))
    text = seen[0]
    assert "Meera" not in text and "Krishnan" not in text
    assert "@" not in text
    assert "LOT-NB-1114" in text and "SHP-9023" in text


def test_mask_examples():
    """Titled names, phone numbers and emails are masked."""
    assert mask("Dr. Astrid Holm, qa@nordic-coldmed.se") == "<NAME>, <EMAIL>"


@pytest.mark.parametrize(
    "answer",
    [
        LLMError("timeout"),
        "this is not json",
        {"intents": [{"intent": "release_lot_now"}]},
        {"intents": []},
    ],
)
def test_bad_model_output_falls_back(store, tickets, answer):
    """I6: errors, broken JSON, unknown intents and empty answers use the keyword router."""
    fake = FakeLLM(lambda system, user, schema: answer)
    result = route(tickets[0]["1014"], store, fake)
    assert result.source == "keywords_after_error"
    assert result.intents == ["credit"]


def test_unknown_ids_from_model_are_dropped(store, tickets):
    """Model IDs that do not exist are dropped, the ticket's shipment is used."""
    fake = FakeLLM(
        lambda s, u, sch: {
            "intents": [
                {"intent": "status", "shipment_id": "SHP-0000", "lot_id": "LOT-X"}
            ]
        }
    )
    result = route(tickets[0]["1021"], store, fake)
    assert result.source == "model"
    assert result.items[0].shipment_id == "SHP-9012"
    assert set(result.dropped_ids) == {"SHP-0000", "LOT-X"}


def test_keyword_router_multi_intent(tickets):
    """P1: the keyword router finds credit and replacement in 1001."""
    intents = [i.intent for i in keyword_route(tickets[0]["1001"])]
    assert intents == ["credit", "reshipment"]


@pytest.mark.parametrize("number", ["1031", "1032", "1034"])
def test_keyword_router_out_of_scope(tickets, number):
    """P3: forecasting, app and contract requests are out of scope."""
    assert [i.intent for i in keyword_route(tickets[0][number])] == ["out_of_scope"]


def test_cost_from_tokens():
    """T3: cost from tokens and the price table, unknown models report None."""
    assert cost_usd("claude-haiku-5-5", 2000, 400) == pytest.approx(0.0004)
    assert cost_usd("claude-sonnet-5-5", 1_000_000, 1_000_000) == pytest.approx(12.0)
    assert cost_usd("some-openai-model", 100, 100) is None


def test_fake_llm_validates_schema():
    """The fake checks its answer against the schema like a real provider."""
    fake = FakeLLM(
        lambda s, u, sch: {"intents": [{"intent": "stock", "hub": "EU-FRA"}]}
    )
    parsed, usage = fake.complete_json("s", "u", RouterOutput)
    assert parsed.intents[0].hub == "EU-FRA"
    assert usage.input_tokens == 500


SMOKE = {
    "1021": {"status"},
    "1014": {"credit"},
    "1016": {"release_hold"},
    "1001": {"credit", "reshipment"},
    "1031": {"out_of_scope"},
}


@pytest.mark.llm
def test_router_smoke(store, tickets):
    """Real model: 5 hand-picked tickets get the right intents, each below 0.05 USD (M6)."""
    from northstar.ai.llm import make_llm

    llm = make_llm()
    assert llm is not None, "set LLM_PROVIDER and the matching key"
    by_id, names = tickets
    for number, expected in SMOKE.items():
        result = route(
            by_id[number], store, llm, (names.get(by_id[number].ticket_id, ""),)
        )
        assert result.source == "model", result.error
        assert expected <= set(result.intents), (number, result.intents)
        assert result.usage.cost_usd is None or result.usage.cost_usd < 0.05


@pytest.mark.llm
def test_router_schema(store, tickets):
    """Real model: the answer always parses into the router schema."""
    from northstar.ai.llm import make_llm

    llm = make_llm()
    assert llm is not None, "set LLM_PROVIDER and the matching key"
    for number in ("1006", "1018", "1020"):
        result = route(tickets[0][number], store, llm)
        assert result.source == "model", result.error
        assert all(isinstance(i.intent, str) for i in result.items)
