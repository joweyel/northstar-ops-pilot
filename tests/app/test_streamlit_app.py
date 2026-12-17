"""Smoke tests for the Streamlit demo, run headless with the keyword router."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")


@pytest.fixture()
def app(monkeypatch):
    """The app with the model switched off, so no model call is made.

    Returns
    -------
    AppTest
    """
    monkeypatch.setattr("northstar.ai.llm.make_llm", lambda *a, **k: None)
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    assert not at.exception
    return at


def _run_ticket(at: AppTest, number: str) -> AppTest:
    """Select a ticket and press the run button.

    Parameters
    ----------
    at : AppTest
    number : str

    Returns
    -------
    AppTest
    """
    at.button(key=f"open_TKT-2026-{number}").click().run()
    assert any(c.value.startswith(f"TKT-2026-{number},") for c in at.caption)
    next(b for b in at.button if b.label == "Run pilot on this ticket").click().run()
    assert not at.exception
    return at


def test_app_starts(app):
    """A7: the app loads with the inbox of 35 tickets."""
    assert len([b for b in app.button if b.key and b.key.startswith("open_")]) == 35


def test_clean_credit_approve_and_commit(app):
    """1014: the card is approved by the suggested Tier-1 agent and committed to the ERP."""
    _run_ticket(app, "1014")
    next(b for b in app.button if b.label == "Approve").click().run()
    next(b for b in app.button if b.label == "Commit to ERP").click().run()
    assert not app.exception
    assert any("Written to the ERP" in s.value for s in app.success)


def test_trap_ticket_shows_escalation(app):
    """1016: escalated, no card, the trace tab lists the gate spans."""
    _run_ticket(app, "1016")
    text = " ".join(m.value for m in app.markdown)
    assert "Escalated to" in text
    assert not [b for b in app.button if b.label == "Approve"]
    assert any("gate: G10 external override" in e.label for e in app.expander)
