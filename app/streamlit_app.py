"""Demo surface for the Northstar operations pilot.

Run with ``uv run streamlit run app/streamlit_app.py``.

Tabs
----
Inbox
    Pick a ticket, run the pilot, read the decision, the draft reply, the
    checks with their sources, approve or edit preview cards, and follow the
    trace step by step.
Eval
    The latest eval report (``runtime/eval``), and the earlier runs kept in
    ``eval/results``.

The app holds no business logic. It calls the same pipeline as the eval. The
mock ERP runs in process with a fresh database per browser session, so the
demo needs no second server.
"""

from __future__ import annotations

import json
from pathlib import Path

import streamlit as st
from fastapi.testclient import TestClient

from mock_erp.app import create_app
from northstar import config, tracing
from northstar.actions.erp_client import ERPClient
from northstar.actions.tools import BLOCKED, COMMITTED, REFUSED, PreviewCard
from northstar.actions.workflow import (
    APPROVAL,
    DECLINE,
    ESCALATE,
    CaseFile,
    Pipeline,
    build_pipeline,
)
from northstar.ai.intake import load_tickets
from northstar.ai.llm import make_llm
from northstar.data.models import Ticket

st.set_page_config(page_title="Northstar Ops Pilot", page_icon="🧊", layout="wide")

OUTCOME_LOOK = {
    "answer": ("Answered", "green"),
    APPROVAL: ("Waiting for approval", "blue"),
    ESCALATE: ("Escalated to a human", "orange"),
    DECLINE: ("Declined, out of scope", "gray"),
}
CARD_LOOK = {
    "PROPOSED": "blue",
    "APPROVED": "violet",
    COMMITTED: "green",
    REFUSED: "red",
    BLOCKED: "red",
}


@st.cache_resource
def _tracing() -> bool:
    """Set up tracing once per server process.

    Returns
    -------
    bool
    """
    tracing.setup_tracing(json_folder=config.TRACE_DIR)
    return True


@st.cache_resource
def _tickets() -> tuple[list[Ticket], dict[str, str]]:
    """Load the tickets once.

    Returns
    -------
    tuple of (list, dict)
        Tickets and sender display names.
    """
    return load_tickets()


def _pipeline(use_model: bool) -> Pipeline:
    """Pipeline per browser session, with its own mock ERP database.

    Parameters
    ----------
    use_model : bool
        True for the configured model router, False for keywords.

    Returns
    -------
    Pipeline
    """
    key = f"pipeline_{use_model}"
    if key not in st.session_state:
        if "erp" not in st.session_state:
            st.session_state.erp = ERPClient(
                http=TestClient(create_app(db_path=":memory:"))
            )
        _, names = _tickets()
        st.session_state[key] = build_pipeline(
            st.session_state.erp, "auto" if use_model else None, names
        )
    return st.session_state[key]


def _badge(text: str, color: str) -> None:
    """Show a coloured status badge.

    Parameters
    ----------
    text : str
    color : str
    """
    st.badge(text, color=color)


def _show_checks(case: CaseFile) -> None:
    """All checks of a case as a table.

    Parameters
    ----------
    case : CaseFile
    """
    rows = []
    for g in case.checks:
        rows.append(
            {
                "Request": "Ticket",
                "Check": g.gate,
                "Passed": g.passed,
                "Reason": g.reason,
                "Source": g.source,
            }
        )
    for r in case.results:
        for g in r.gates:
            rows.append(
                {
                    "Request": r.intent,
                    "Check": g.gate,
                    "Passed": g.passed,
                    "Reason": g.reason,
                    "Source": g.source,
                }
            )
    if rows:
        st.dataframe(rows, hide_index=True, use_container_width=True)
    else:
        st.caption("No checks were needed for this ticket.")


def _show_card(card: PreviewCard, pipeline: Pipeline) -> None:
    """A preview card with approve, edit and commit.

    Parameters
    ----------
    card : PreviewCard
    pipeline : Pipeline
    """
    tools = pipeline.tools
    with st.container(border=True):
        top = st.columns([3, 2])
        top[0].markdown(f"**{card.card_id}**, `{card.tool}`")
        with top[1]:
            _badge(card.status, CARD_LOOK.get(card.status, "gray"))
        st.json(card.params, expanded=False)
        need = ", ".join(
            f"{role} (suggested {card.suggested.get(role) or 'nobody active'})"
            for role in card.required_roles
        )
        st.markdown(f"**Needs approval by:** {need}")
        if card.approvals:
            st.markdown(
                "**Approved by:** "
                + ", ".join(f"{r}: {s}" for r, s in card.approvals.items())
            )
        if card.refusal:
            st.error("Commit refused: " + ". ".join(card.refusal))
        if card.result:
            st.success(f"Written to the ERP: {card.result}")
        if card.status in (COMMITTED, REFUSED, BLOCKED):
            return

        if card.tool == "issue_credit_memo":
            amount = st.number_input(
                "Amount (USD)",
                value=float(card.params["amount_usd"]),
                step=50.0,
                key=f"amt_{card.card_id}",
            )
            if amount != float(card.params["amount_usd"]) and st.button(
                "Save amount", key=f"edit_{card.card_id}"
            ):
                tools.edit(card, amount_usd=amount)
                st.rerun()
        staff = [s.staff_id for s in pipeline.store.all_staff()]
        suggested = next(iter(card.suggested.values()), None)
        cols = st.columns([2, 1, 1])
        approver = cols[0].selectbox(
            "Approver",
            staff,
            index=staff.index(suggested) if suggested in staff else 0,
            key=f"who_{card.card_id}",
        )
        if cols[1].button("Approve", key=f"ok_{card.card_id}", type="primary"):
            try:
                tools.approve(card, approver)
            except PermissionError as exc:
                st.session_state[f"msg_{card.card_id}"] = str(exc)
            st.rerun()
        if cols[2].button(
            "Commit to ERP",
            key=f"commit_{card.card_id}",
            disabled=card.status != "APPROVED",
        ):
            tools.commit(card)
            st.rerun()
        if f"msg_{card.card_id}" in st.session_state:
            st.warning(st.session_state.pop(f"msg_{card.card_id}"))


def _show_trace(ticket_id: str) -> None:
    """The trace of a ticket, one expander per step.

    Parameters
    ----------
    ticket_id : str
    """
    path = config.TRACE_DIR / f"{ticket_id}.json"
    if not path.exists():
        st.caption("No trace yet.")
        return
    spans = sorted(json.loads(path.read_text())["spans"], key=lambda s: s["start"])
    st.caption(f"{len(spans)} spans, {path.name}")
    for span in spans:
        attrs = span["attributes"]
        label = span["name"]
        if span["name"] == "gate":
            mark = "✅" if attrs.get("gate.passed") else "⛔"
            label = f"{mark} gate: {attrs.get('gate.name')}"
        elif span["name"] == "intent":
            label = f"intent: {attrs.get('intent.name')}, {attrs.get('intent.outcome')}"
        elif span["name"] == "route":
            label = f"route: {attrs.get('route.source')} {attrs.get('route.intents')}"
        with st.expander(f"{label}  ({span['duration_ms']} ms)"):
            st.json(attrs, expanded=True)


def inbox_tab(use_model: bool) -> None:
    """Ticket list, decision, reply, cards and trace.

    Parameters
    ----------
    use_model : bool
    """
    tickets, _ = _tickets()
    by_id = {t.ticket_id: t for t in tickets}
    left, right = st.columns([1, 2.4], gap="large")
    with left:
        st.subheader("Inbox")
        choice = st.radio(
            "Ticket",
            list(by_id),
            format_func=lambda tid: f"{tid[-4:]}  {by_id[tid].subject[:44]}",
            label_visibility="collapsed",
        )
    ticket = by_id[choice]
    with right:
        with st.container(border=True):
            st.markdown(f"#### {ticket.subject}")
            st.caption(
                f"{ticket.ticket_id}, {ticket.channel}, from {ticket.sender}, {ticket.timestamp}"
            )
            st.write(ticket.body)
        if st.button("Run pilot on this ticket", type="primary"):
            st.session_state.setdefault("cases", {})[choice] = _pipeline(
                use_model
            ).process(ticket)
        case = st.session_state.get("cases", {}).get(choice)
        if case is None:
            st.info("Run the pilot to see the decision, the draft reply and the trace.")
            return
        _show_case(case, _pipeline(use_model))


def _show_case(case: CaseFile, pipeline: Pipeline) -> None:
    """Decision, reply, cards, escalations, checks and trace of one case.

    Parameters
    ----------
    case : CaseFile
    pipeline : Pipeline
    """
    text, color = OUTCOME_LOOK[case.outcome]
    kpi = st.columns(4)
    with kpi[0]:
        _badge(text, color)
    kpi[1].metric("Requests", len(case.results))
    kpi[2].metric(
        "Cost", f"${case.cost_usd:.5f}" if case.cost_usd is not None else "unknown"
    )
    kpi[3].metric("Latency", f"{case.latency_ms:.0f} ms")
    st.caption(
        f"Router: {case.route['source']}, intents: {', '.join(case.route['intents'])}"
    )

    decision, checks, trace = st.tabs(["Decision", "Checks and case file", "Trace"])
    with decision:
        st.markdown("**Draft reply**")
        st.code(case.reply, language=None, wrap_lines=True)
        for esc in case.escalations:
            with st.container(border=True):
                st.markdown(
                    f"**Escalated to {esc.staff_name or 'nobody active'}** ({esc.role}, {esc.staff_id}), "
                    f"queue {esc.queue}, priority {esc.priority}"
                )
                st.write(esc.reason)
                if esc.erp_id:
                    st.caption(f"Logged in the ERP as {esc.erp_id}")
        for card in case.cards:
            _show_card(card, pipeline)
    with checks:
        _show_checks(case)
        if case.terms:
            st.markdown("**Ambiguous words resolved**")
            st.dataframe(case.terms, hide_index=True, use_container_width=True)
        if case.unknowns:
            st.markdown("**Open points**")
            for item in case.unknowns:
                st.write(f"- {item}")
        st.markdown("**Records used**")
        st.json(case.records, expanded=False)
    with trace:
        _show_trace(case.ticket_id)


def eval_tab() -> None:
    """Latest eval report and earlier runs."""
    reports = []
    latest = config.RUNTIME_DIR / "eval" / "results.md"
    if latest.exists():
        reports.append(("Latest run", latest))
    kept = Path(config.ROOT) / "eval" / "results"
    reports += [(p.stem.replace("_", " "), p) for p in sorted(kept.glob("*.md"))]
    if not reports:
        st.info("No eval run yet. Run `uv run python eval/run_eval.py --no-llm`.")
        return
    names = [name for name, _ in reports]
    pick = st.pills("Report", names, default=names[0])
    path = dict(reports).get(pick or names[0])
    st.markdown(path.read_text(encoding="utf-8"))


def main() -> None:
    """Page layout."""
    _tracing()
    with st.sidebar:
        st.title("Northstar Ops Pilot")
        st.caption("Phase 1 pilot on the 35 sample tickets. Scenario date 2026-12-01.")
        has_model = make_llm() is not None
        use_model = st.toggle(
            "Use the model router", value=has_model, disabled=not has_model
        )
        st.caption(
            "Off: keyword router, no cost. On: masked text goes to the configured model."
        )
        if st.button("Reset demo (new ERP, clear results)"):
            for key in list(st.session_state):
                del st.session_state[key]
            st.rerun()
        st.divider()
        st.caption(
            "Nothing is written to the ERP without a human approval and a commit check."
        )
    inbox, evaluation = st.tabs(["Inbox", "Eval"])
    with inbox:
        inbox_tab(use_model)
    with evaluation:
        eval_tab()


main()
