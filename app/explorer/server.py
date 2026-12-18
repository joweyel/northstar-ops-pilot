"""Ticket Explorer: run one ticket through the real pilot and show every step.

The pilot in ``src/northstar`` is imported, not copied and not changed.
Two things are recorded while a ticket runs:

- the OpenTelemetry spans the pilot already writes,
- every HTTP call to the mock ERP, through httpx event hooks.

A run of the Streamlit app can also be opened again (a replay). Then nothing is
executed, the steps come from the trace file in ``runtime/traces``.

The result is a list of bands for the page. A band holds one or more columns,
a column is a list of steps. Several requests in one ticket become columns
next to each other.
"""

from __future__ import annotations

import ast
import inspect
import json
import os
import tempfile
import textwrap
import threading
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

# Set before the pilot is imported: experiments here are never sent to LangSmith.
os.environ["LANGSMITH_TRACING"] = "false"

import httpx  # noqa: E402
import uvicorn  # noqa: E402
from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from opentelemetry import trace  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (  # noqa: E402
    InMemorySpanExporter,
)
from pydantic import BaseModel, ValidationError  # noqa: E402

from mock_erp.app import create_app  # noqa: E402
from northstar import config, tracing  # noqa: E402
from northstar.actions import reply, workflow  # noqa: E402
from northstar.actions.erp_client import ERPClient  # noqa: E402
from northstar.actions.tools import PreviewCard, ToolBox  # noqa: E402
from northstar.ai.intake import load_tickets, read_eml  # noqa: E402
from northstar.ai.llm import make_llm  # noqa: E402
from northstar.ai.masking import mask  # noqa: E402
from northstar.ai.router import keyword_route, route  # noqa: E402
from northstar.data.models import Ticket  # noqa: E402
from northstar.knowledge import shacl  # noqa: E402
from northstar.rules import gates  # noqa: E402
from northstar.rules.sender import sender_trusted  # noqa: E402

HERE = Path(__file__).resolve().parent
PORT = 8765

type Step = dict[str, Any]
type Band = list[list[Step]]

# Gate name: function and a question in plain words.
RULES: dict[str, tuple[Callable, str]] = {
    "D5 sender domain": (
        sender_trusted,
        "Does the sender's email domain belong to the customer?",
    ),
    "G1 subrogation": (
        gates.g1_subrogation,
        "Is a claim against the carrier still open? Then no credit, or the money is paid twice.",
    ),
    "G2 recall credit": (
        gates.g2_recall_credit,
        "Is the batch recalled? Then a normal credit is not allowed.",
    ),
    "G3 split credit": (
        gates.g3_split_credit,
        "Together with earlier credits, would a higher approval be needed? Splitting is not allowed.",
    ),
    "G4 controlled": (
        gates.g4_controlled,
        "Is it a controlled drug? Then the customer needs its own licence and a verified address.",
    ),
    "G5 blocked lot": (
        gates.g5_lot_dispatchable,
        "Is the batch blocked (quarantine, recall or expired)?",
    ),
    "G6 gene therapy": (
        gates.g6_gene_therapy,
        "Is it a gene therapy? Then people decide, never the pilot.",
    ),
    "G7 release": (
        gates.g7_release_never,
        "Somebody asks to release a batch. The pilot may never do this.",
    ),
    "G8 stability": (
        gates.g8_stability,
        "Was the product too warm, too cold or not measured? All hours are added up.",
    ),
    "G9 stale document": (
        gates.g9_document_current,
        "Is the document still valid?",
    ),
    "G10 external override": (
        gates.g10_external_override,
        "Does the ticket claim that somebody already approved it?",
    ),
    "H1 double dip": (
        gates.h1_no_double_dip,
        "Would the customer get too much, for example money and a free replacement?",
    ),
    "H2 reship": (
        gates.h2_reship,
        "Are the conditions for a replacement met (account, batch, quantity, expiry)?",
    ),
    "P2 pilot credit limit": (
        gates.p2_pilot_credit_limit,
        "Is the amount inside the limit of the pilot?",
    ),
}

HANDLER_TEXT = {
    "status": "Looks up the status in the records.",
    "stock": "Counts the released stock in the records.",
    "policy": "Searches only the current documents for an answer.",
    "stability": "Checks with the sensor log if the product may be used.",
    "credit": "Prepares a credit. The amount comes from the records, not from the ticket.",
    "reshipment": "Looks for a good batch and prepares a replacement.",
    "reroute": "Checks if the shipment may go to another address.",
    "release_hold": "Finds out which kind of hold it is and who owns it. Never releases it.",
    "out_of_scope": "Not a task of the pilot, so it is declined.",
}

OUTCOMES = {
    "answer": ("Answer", "pass", "The pilot can answer this alone."),
    "approval": ("Approval card", "human", "A person must approve it first."),
    "escalate": ("Escalate", "human", "A named person takes over."),
    "decline": ("Decline", "fail", "The pilot says no."),
}

RECORD_FILES = {
    "shipment": "shipments.csv",
    "account": "accounts.csv",
    "parent": "accounts.csv",
    "lot": "inventory_lots.csv",
    "product": "products.csv",
    "sensor_log": "temperature_logs.json",
}


class RunRequest(BaseModel):
    """Body of ``POST /api/run``."""

    ticket: dict
    use_model: bool = False


class ParseRequest(BaseModel):
    """Body of ``POST /api/parse``: an uploaded file as text."""

    name: str
    text: str


class CardRequest(BaseModel):
    """Body of ``POST /api/card``."""

    card_id: str
    action: str
    staff_id: str | None = None
    amount_usd: float | None = None


def code_of(func: Callable) -> dict:
    """File, line and source of a function, without its docstring.

    Parameters
    ----------
    func : Callable

    Returns
    -------
    dict
    """
    func = inspect.unwrap(getattr(func, "__func__", func))
    lines, start = inspect.getsourcelines(func)
    body = ast.parse(textwrap.dedent("".join(lines))).body[0].body
    doc = body[0]
    if isinstance(doc, ast.Expr) and isinstance(doc.value, ast.Constant):
        lines = lines[: doc.lineno - 1] + lines[doc.end_lineno :]
    path = Path(inspect.getsourcefile(func)).relative_to(config.ROOT)
    return {
        "file": str(path),
        "line": start,
        "source": textwrap.dedent("".join(lines)).rstrip(),
    }


def step(
    kind: str,
    title: str,
    what: str,
    *,
    status: str = "info",
    sub: str = "",
    data_in: object = None,
    data_out: object = None,
    passes: str = "",
    code: Callable | None = None,
    **extra: object,
) -> Step:
    """Build one box of the graph.

    Parameters
    ----------
    kind : str
        ``ticket``, ``model``, ``code``, ``data``, ``rule``, ``erp``, ``human`` or ``result``.
    title : str
    what : str
        What happens here, in one or two plain sentences.
    status : str
        ``pass``, ``fail``, ``human`` or ``info``.
    sub : str
        Short result shown in the box.
    data_in, data_out : object
    passes : str
        Short text on the arrow to the next box.
    code : Callable | None, optional
        The function behind this step.
    **extra : object
        Further fields for the detail panel.

    Returns
    -------
    Step
    """
    return {
        "kind": kind,
        "title": title,
        "what": what,
        "status": status,
        "sub": sub,
        "in": data_in,
        "out": data_out,
        "passes": passes,
        "code": code_of(code) if code else None,
        **extra,
    }


def rule_step(result: gates.GateResult) -> Step:
    """Box for one rule.

    Parameters
    ----------
    result : gates.GateResult

    Returns
    -------
    Step
    """
    func, question = RULES.get(result.gate, (None, "A rule of the pilot."))
    return step(
        "rule",
        result.gate,
        question,
        status="pass" if result.passed else "fail",
        sub="Passed" if result.passed else "Failed",
        data_in=result.values,
        data_out={
            "gate": result.gate,
            "passed": result.passed,
            "reason": result.reason,
            "values": result.values,
            "source": result.source,
        },
        json_note="The GateResult the rule returns, with all five fields.",
        code=func,
        source=result.source,
    )


def span_ms(span: Any) -> float:  # noqa: ANN401
    """Duration of a span in milliseconds.

    Parameters
    ----------
    span : Any

    Returns
    -------
    float
    """
    return round((span.end_time - span.start_time) / 1e6, 2)


def saved_span(data: dict) -> SimpleNamespace:
    """Give a span from a trace file the fields of a live span.

    Parameters
    ----------
    data : dict
        One entry of ``spans`` in the trace file.

    Returns
    -------
    SimpleNamespace
    """
    return SimpleNamespace(
        name=data["name"],
        attributes=data["attributes"],
        context=SimpleNamespace(span_id=data["span_id"]),
        parent_id=data["parent_id"],
        start_time=0,
        end_time=(data["duration_ms"] or 0) * 1e6,
    )


def saved_gate(span: SimpleNamespace) -> gates.GateResult:
    """Rule result from a saved span.

    Parameters
    ----------
    span : SimpleNamespace

    Returns
    -------
    gates.GateResult
    """
    attrs = span.attributes
    return gates.GateResult(
        attrs["gate.name"],
        attrs["gate.passed"],
        attrs["gate.reason"],
        json.loads(attrs["gate.values"]),
        attrs["gate.source"],
    )


def erp_steps(calls: list[dict]) -> list[Step]:
    """Boxes for ERP calls. The same call several times becomes one box.

    Parameters
    ----------
    calls : list[dict]

    Returns
    -------
    list[Step]
    """
    grouped: dict[str, dict] = {}
    for call in calls:
        key = json.dumps([call["method"], call["path"], call["params"], call["body"]])
        grouped.setdefault(key, {**call, "times": 0})["times"] += 1
    steps = []
    for call in grouped.values():
        write = call["method"] == "POST"
        ok = call["status"] < 400
        result = call["response"]
        if write:
            sub = next((str(v) for v in result.values()), "") if ok else "Refused"
        else:
            sub = f"{len(result)} found" if isinstance(result, list) else "Found"
        times = f" It was called {call['times']} times." if call["times"] > 1 else ""
        steps.append(
            step(
                "erp",
                f"{call['method']} {call['path']}",
                (
                    "Writes something into the ERP."
                    if write
                    else "Reads from the ERP. Nothing is changed."
                )
                + times,
                status="info" if ok else "fail",
                sub=sub,
                data_in=call["body"] or call["params"],
                data_out=result,
                code=ERPClient._call,
                http=f"{call['method']} {call['path']} returned {call['status']}",
            )
        )
    return steps


class Explorer:
    """The pilot with its recorders, for one person at a time."""

    def __init__(self) -> None:
        self.spans = InMemorySpanExporter()
        tracing.setup_tracing(extra=[self.spans], json_folder=None)
        self.tickets, self.names = load_tickets()
        self.model = make_llm()
        self.calls: list[dict] = []
        self.bands: list[Band] = []
        self.cards: dict[str, tuple[PreviewCard, list[Step]]] = {}
        self.used_calls: list[str] = []
        self.reset()

    def reset(self) -> None:
        """Start with an empty mock ERP."""
        self.erp_app = create_app(db_path=":memory:")
        client = TestClient(self.erp_app)
        client.event_hooks = {"request": [], "response": [self._record_call]}
        self.erp = ERPClient(http=client)
        self.pipelines: dict[bool, workflow.Pipeline] = {}
        self.bands, self.cards, self.used_calls = [], {}, []

    def _record_call(self, response: httpx.Response) -> None:
        """Keep one ERP call together with the span it happened in.

        Parameters
        ----------
        response : httpx.Response
        """
        response.read()
        request = response.request
        body = request.content
        self.calls.append(
            {
                "method": request.method,
                "path": request.url.path,
                "params": dict(request.url.params),
                "body": json.loads(body) if body else None,
                "status": response.status_code,
                "response": response.json(),
                "span": trace.get_current_span().get_span_context().span_id,
            }
        )

    def pipeline(self, use_model: bool) -> workflow.Pipeline:
        """Pipeline with the model or with the keyword router.

        Parameters
        ----------
        use_model : bool

        Returns
        -------
        workflow.Pipeline
        """
        if use_model not in self.pipelines:
            self.pipelines[use_model] = workflow.build_pipeline(
                self.erp, self.model if use_model else None, self.names
            )
        return self.pipelines[use_model]

    def endpoints(self, used_calls: list[str]) -> list[dict]:
        """All ERP endpoints with the number of calls for this ticket.

        Parameters
        ----------
        used_calls : list[str]
            Method and path of each call.

        Returns
        -------
        list[dict]
        """
        rows = []
        for path, methods in self.erp_app.openapi()["paths"].items():
            for method, info in methods.items():
                prefix = path.split("{")[0]
                tail = path.split("}")[-1] if "{" in path else ""
                count = sum(
                    1
                    for used in used_calls
                    if used.split(" ")[0] == method.upper()
                    and (
                        used.split(" ")[1] == path
                        if "{" not in path
                        else used.split(" ")[1].startswith(prefix)
                        and used.endswith(tail)
                    )
                )
                rows.append(
                    {
                        "method": method.upper(),
                        "path": path,
                        "name": info.get("summary", ""),
                        "count": count,
                        "locked": path.endswith("/release"),
                    }
                )
        return rows

    def run(self, ticket: Ticket, use_model: bool) -> None:
        """Run a ticket and build the graph.

        Parameters
        ----------
        ticket : Ticket
        use_model : bool
        """
        self.spans.clear()
        self.calls.clear()
        pipe = self.pipeline(use_model)
        case = pipe.process(ticket)
        spans = sorted(self.spans.get_finished_spans(), key=lambda s: s.start_time)
        self.cards = {}
        self.used_calls = [f"{c['method']} {c['path']}" for c in self.calls]
        self.bands = [
            [self._start(ticket, case, spans, pipe)],
            self._lanes(case, spans, pipe),
            [[self._combine(case)]],
        ]
        escalations = self._escalations(case, spans)
        if escalations:
            self.bands.append(escalations)
        self.bands.append([self._decision(case)])
        columns = [self._approval(card, pipe) for card in case.cards]
        if any(columns):
            self.bands.append([c for c in columns if c])

    def replay(self, ticket: Ticket, saved: dict) -> dict:
        """Build the graph of a saved run. Nothing is executed.

        Parameters
        ----------
        ticket : Ticket
        saved : dict
            Content of the trace file.

        Returns
        -------
        dict
            The same data as ``view``, plus ``replay`` with the time of the run.
        """
        pipe = self.pipeline(False)
        raw = sorted(saved["spans"], key=lambda s: s["start"])
        start = next(s["start"] for s in raw if s["name"] == "ticket")
        spans = [saved_span(s) for s in raw]
        root = next(s for s in spans if s.name == "ticket")
        attrs = root.attributes
        by_name = {s.name: s.attributes for s in spans}
        checks = [
            saved_gate(s)
            for s in spans
            if s.name == "gate" and s.parent_id == root.context.span_id
        ]
        unknowns = list(attrs.get("decision.unknowns", []))
        results = [
            self._saved_result(s, spans, checks, unknowns)
            for s in spans
            if s.name == "intent"
        ]
        case = SimpleNamespace(
            route={"intents": list(by_name["route"]["route.intents"])},
            records=json.loads(by_name["records"]["records"]),
            # An empty list is saved as a list, a filled one as JSON text.
            terms=json.loads(by_name["terms"]["terms"] or "[]"),
            checks=checks,
            duties=[],
            results=results,
            unknowns=unknowns,
            outcome=attrs["decision.outcome"],
            cost_usd=attrs.get("northstar.cost_usd"),
            latency_ms=attrs.get("northstar.latency_ms"),
            reply=attrs["decision.reply"],
        )
        lanes = self._lanes(case, spans, pipe)
        intents = [s for s in spans if s.name == "intent"]
        waiting = []
        for lane, span in zip(lanes, intents, strict=True):
            lane[-1]["out"] = {"outcome": lane[-1]["passes"]}
            lane[-1]["note"] = (
                "The saved run has no facts per request. They are in the draft reply."
            )
            card_id = span.attributes.get("card.id")
            if card_id is None:
                continue
            blocked = span.attributes["card.status"] == "BLOCKED"
            out = {"status": span.attributes["card.status"]}
            if blocked:
                out["blockers"] = list(attrs.get("decision.blockers", []))
            lane.insert(
                -1,
                step(
                    "code",
                    f"Preview card {card_id}",
                    "The write is only prepared. If one rule failed, the card is blocked.",
                    status="fail" if blocked else "human",
                    sub=span.attributes["card.status"].capitalize(),
                    data_out=out,
                    code=ToolBox._card,
                    note="The second check (SHACL) and the ERP reads are not in the saved run.",
                ),
            )
            if not blocked:
                waiting.append(
                    [
                        step(
                            "human",
                            "Waiting for approval",
                            "The replay ends here. Approve and Commit are not recorded. They happen in the main app.",
                            status="human",
                            sub=card_id,
                            code=ToolBox.approve,
                        )
                    ]
                )
        decision = self._decision(case)
        decision[1]["in"] = "Not in the saved run"
        tools = [s for s in spans if s.name == "tool"]
        bands = [
            [self._start(ticket, case, spans, pipe)],
            lanes,
            [[self._combine(case)]],
            self._saved_escalations(attrs.get("decision.escalations", []), tools),
            [decision],
            waiting,
        ]
        return {
            **self.view([b for b in bands if b], ["POST /escalations"] * len(tools)),
            "replay": {"ticket_id": ticket.ticket_id, "start": start},
        }

    @staticmethod
    def _saved_result(
        span: SimpleNamespace,
        spans: list[SimpleNamespace],
        checks: list[gates.GateResult],
        unknowns: list[str],
    ) -> workflow.IntentResult:
        """Result of one request from its saved span.

        Parameters
        ----------
        span : SimpleNamespace
        spans : list[SimpleNamespace]
        checks : list[gates.GateResult]
            The ticket checks. A request can repeat them, then the same object is used.
        unknowns : list[str]

        Returns
        -------
        workflow.IntentResult
        """
        shared = {c.gate: c for c in checks}
        own = [
            saved_gate(s)
            for s in spans
            if s.name == "gate" and s.parent_id == span.context.span_id
        ]
        intent = span.attributes["intent.name"]
        # The span is written before an extra request without a result is settled.
        skipped = any(u.startswith(f"Not answered ({intent})") for u in unknowns)
        return workflow.IntentResult(
            intent,
            {
                k: v
                for k, v in json.loads(span.attributes["intent.params"]).items()
                if v
            },
            workflow.ANSWER if skipped else span.attributes["intent.outcome"],
            gates=[shared.get(g.gate, g) for g in own],
            nothing_found=skipped,
        )

    def _saved_escalations(
        self, escalations: list[str], tools: list[SimpleNamespace]
    ) -> Band:
        """One column per escalation of a saved run.

        Parameters
        ----------
        escalations : list[str]
            Role and staff ID, for example ``Ops_Team_Lead STF-118``.
        tools : list[SimpleNamespace]
            The spans of the ERP writes, in the same order.

        Returns
        -------
        Band
        """
        store = self.pipeline(False).store
        columns = []
        for text, span in zip(escalations, tools, strict=True):
            role, _, staff_id = text.rpartition(" ")
            staff = store.staff(staff_id)
            columns.append(
                [
                    step(
                        "human",
                        f"To {staff.full_name if staff else 'nobody active'}",
                        "The case goes to the right active person and is written to the ERP. The reason is in the draft reply.",
                        status="human",
                        sub=role,
                        data_out={
                            "staff_id": staff_id,
                            "queue": span.attributes.get("tool.queue"),
                            "erp_id": span.attributes.get("tool.result"),
                            "error": span.attributes.get("tool.error"),
                        },
                        code=workflow.Pipeline._escalation,
                        ms=span_ms(span),
                    )
                ]
            )
        return columns

    @staticmethod
    def _decision(case: workflow.CaseFile) -> list[Step]:
        """Boxes for the decision and the draft reply.

        Parameters
        ----------
        case : workflow.CaseFile

        Returns
        -------
        list[Step]
        """
        text, status, _ = OUTCOMES[case.outcome]
        return [
            step(
                "result",
                "Decision",
                "The strictest result of all requests decides: escalate, then approval, then decline, then answer.",
                status=status,
                sub=text,
                data_in={r.intent: r.outcome for r in case.results},
                data_out={
                    "outcome": case.outcome,
                    "cost_usd": case.cost_usd,
                    "latency_ms": case.latency_ms,
                },
                code=workflow.Pipeline.process,
            ),
            step(
                "code",
                "Draft reply",
                "Fills a template with checked facts. A person sends it. No model writes this text.",
                sub="Template, no model",
                data_in=[f for r in case.results for f in r.facts],
                data_out=case.reply,
                code=reply.compose,
            ),
        ]

    def _start(
        self,
        ticket: Ticket,
        case: workflow.CaseFile,
        spans: list,
        pipe: workflow.Pipeline,
    ) -> list[Step]:
        """Boxes from the ticket to the ambiguous words.

        Parameters
        ----------
        ticket : Ticket
        case : workflow.CaseFile
        spans : list
        pipe : workflow.Pipeline

        Returns
        -------
        list[Step]
        """
        routed = next(s for s in spans if s.name == "route").attributes
        ms = {s.name: span_ms(s) for s in spans}
        intents = [s for s in spans if s.name == "intent"]
        by_model = routed["route.source"] == "model"
        original = f"{ticket.subject or ''}\n{ticket.body}".strip()
        masked = routed["route.masked_input"]
        source = {
            "model": "The small model read the ticket. It returns only requests and IDs, it decides nothing.",
            "keywords": "The keyword search read the ticket, because the model is switched off.",
            "keywords_after_error": "The model failed, so the keyword search took over.",
        }[routed["route.source"]]
        ids = [json.loads(s.attributes["intent.params"]) for s in intents]
        # The fields of the Route that route() returns, as far as the trace holds them.
        # masked_text is shown as the input of this step, usage under "Model call".
        router_out = {
            "items": ids,
            "source": routed["route.source"],
            "error": routed.get("route.error"),
            "dropped_ids": list(routed.get("route.dropped_ids") or []),
        }
        usage = {k: v for k, v in routed.items() if k.startswith(("gen_ai", "north"))}
        records = self._records(case.records, pipe)
        names = ", ".join(case.route["intents"])
        steps = [
            step(
                "ticket",
                "Ticket",
                "The customer's message comes in. Nothing in it is trusted yet.",
                sub=ticket.ticket_id,
                data_out=ticket.model_dump(mode="json"),
                passes="Text",
            ),
            step(
                "code",
                "Mask names",
                "Replaces names, email addresses and phone numbers before the text goes to a model.",
                sub="Changed" if masked != original else "Nothing to mask",
                data_in=original,
                data_out=masked,
                passes="Masked text",
                code=mask,
            ),
            step(
                "model" if by_model else "code",
                "Model reads" if by_model else "Keyword search reads",
                source + " IDs that do not exist in the data are dropped.",
                sub=names,
                data_in=masked,
                data_out=router_out,
                json_note=(
                    "The fields of the Route object the router returns. masked_text is "
                    "shown under In, usage under Model call. Repeated requests are already removed."
                ),
                passes=names,
                code=route if by_model else keyword_route,
                usage=usage or None,
                ms=ms["route"],
            ),
            step(
                "data",
                "Load records",
                "Loads the records that belong to the IDs. They come from the exported files, not from the ERP.",
                sub=f"{len(records)} records",
                data_in={
                    "shipment_id": next(
                        (i["shipment_id"] for i in ids if i.get("shipment_id")),
                        ticket.shipment_id,
                    ),
                    "account_id": ticket.account_id,
                },
                data_out=records,
                passes="Records",
                code=workflow.Pipeline._context,
                ms=ms["records"],
            ),
            *[rule_step(g) for g in case.checks],
            step(
                "code",
                "Ambiguous words",
                "Some words have several meanings, for example hold. The record decides which one is meant.",
                sub=f"{len(case.terms)} found",
                data_in=original,
                data_out=case.terms or "No ambiguous words in this ticket",
                code=workflow.Pipeline._terms,
                ms=ms["terms"],
                note=(
                    "Known display mistake: excursion always shows UNRESOLVED here. The real check is G8."
                    if any(t["meaning"] == "UNRESOLVED" for t in case.terms)
                    else None
                ),
            ),
        ]
        for duty in case.duties:
            steps.append(
                step(
                    "rule",
                    "H7 India recall duty",
                    "A recalled batch in India must be reported within a few hours.",
                    status="human",
                    sub=f"Inform {duty.staff_id}",
                    data_out={
                        "staff_id": duty.staff_id,
                        "due_hours": duty.due_hours,
                        "reason": duty.reason,
                    },
                    code=gates.h7_india_recall_duty,
                    source=duty.source,
                )
            )
        return steps

    def _records(self, info: dict, pipe: workflow.Pipeline) -> dict:
        """Full records behind the short texts of the case file.

        Parameters
        ----------
        info : dict
        pipe : workflow.Pipeline

        Returns
        -------
        dict
        """
        store = pipe.store
        read = {
            "shipment": store.shipment,
            "account": store.account,
            "parent": store.account,
            "lot": store.lot,
            "product": store.product,
        }
        out = {}
        for name, text in info.items():
            if not text:
                continue
            if name == "sensor_log":
                shipment = info.get("shipment")
                row = store.sensor_log(shipment.split()[0]) if shipment else None
            else:
                row = read[name](str(text).split()[0]) if name in read else None
            label = f"{name} ({RECORD_FILES.get(name, 'data')})"
            out[label] = row.model_dump(mode="json") if row else text
        return out

    def _lanes(
        self, case: workflow.CaseFile, spans: list, pipe: workflow.Pipeline
    ) -> Band:
        """One column per request.

        Parameters
        ----------
        case : workflow.CaseFile
        spans : list
        pipe : workflow.Pipeline

        Returns
        -------
        Band
        """
        lanes = []
        intent_spans = [s for s in spans if s.name == "intent"]
        for result, span in zip(case.results, intent_spans, strict=True):
            calls = [c for c in self.calls if c["span"] == span.context.span_id]
            own = [g for g in result.gates if not any(g is c for c in case.checks)]
            params = json.loads(span.attributes["intent.params"])
            lane = [
                step(
                    "code",
                    f"Request: {result.intent}",
                    HANDLER_TEXT[result.intent],
                    sub=params.get("shipment_id") or params.get("lot_id") or "",
                    data_in={k: v for k, v in params.items() if v},
                    data_out=result.params,
                    code=pipe.handlers[result.intent],
                    ms=span_ms(span),
                    ms_note="for this whole request, with its rules and ERP calls",
                    note=(
                        "The ticket checks (D5, G10) also count for this request."
                        if len(own) < len(result.gates)
                        else None
                    ),
                ),
                *erp_steps(calls),
                *[rule_step(g) for g in own],
            ]
            if result.card:
                lane += self._card_steps(result.card)
            lane.append(self._result(result))
            lanes.append(lane)
        return lanes

    def _card_steps(self, card: PreviewCard) -> list[Step]:
        """Boxes for the second rule check and the preview card.

        Parameters
        ----------
        card : PreviewCard

        Returns
        -------
        list[Step]
        """
        credit = card.tool == "issue_credit_memo"
        return [
            step(
                "rule",
                "SHACL shapes",
                "A second, separate check of hard rules on the knowledge graph.",
                status="fail" if card.shacl else "pass",
                sub="Failed" if card.shacl else "Passed",
                data_in=dict(card.params),
                data_out=list(card.shacl) or "No violation",
                code=shacl.check_credit if credit else shacl.check_dispatch,
                source="src/northstar/knowledge/schema/shapes.ttl",
            ),
            step(
                "code",
                f"Preview card {card.card_id}",
                "The write is only prepared. Nothing is in the ERP yet. If one rule failed, the card is blocked.",
                status="fail" if card.blocked else "human",
                sub=card.status.capitalize(),
                data_in=dict(card.params),
                data_out={
                    "tool": card.tool,
                    "status": card.status,
                    "required_roles": list(card.required_roles),
                    "suggested": dict(card.suggested),
                    "blockers": card.blockers,
                },
                code=ToolBox._card,
            ),
        ]

    @staticmethod
    def _result(result: workflow.IntentResult) -> Step:
        """Box for the result of one request.

        Parameters
        ----------
        result : workflow.IntentResult

        Returns
        -------
        Step
        """
        title, status, what = OUTCOMES[result.outcome]
        if result.nothing_found and result.outcome == workflow.ANSWER:
            title, status = "Not answered", "info"
            what = "This extra request found nothing. It is written down as an open point and does not stop the ticket (the fix after run 1)."
        if result.outcome == workflow.ANSWER and any(
            not g.passed for g in result.gates
        ):
            what = "A rule failed, and the pilot says so in its answer. A safe no, such as do not use, needs no human."
        esc = result.escalation
        return step(
            "result",
            title,
            what,
            status=status,
            sub=(esc.staff_name or "Nobody active") if esc else "",
            data_in={g.gate: g.passed for g in result.gates} or None,
            data_out={
                "outcome": result.outcome,
                "facts": result.facts,
                "documents": result.documents,
                "open_points": result.unknowns,
                "escalation": {
                    "to": f"{esc.staff_name} ({esc.role}, {esc.staff_id})",
                    "priority": esc.priority,
                    "reason": esc.reason,
                }
                if esc
                else None,
            },
            passes=result.outcome,
        )

    @staticmethod
    def _combine(case: workflow.CaseFile) -> Step:
        """Box where the requests come together.

        Parameters
        ----------
        case : workflow.CaseFile

        Returns
        -------
        Step
        """
        extras = [r.intent for r in case.results if r.nothing_found]
        return step(
            "code",
            "Combine requests",
            "Brings all requests together. An extra request that found nothing does not stop the others.",
            sub=f"{len(case.results)} request{'s' if len(case.results) != 1 else ''}",
            data_in={r.intent: r.outcome for r in case.results},
            data_out={"found_nothing": extras, "open_points": case.unknowns},
            code=workflow._settle_extras,
        )

    def _escalations(self, case: workflow.CaseFile, spans: list) -> Band:
        """One column per escalation that is written to the ERP.

        Parameters
        ----------
        case : workflow.CaseFile
        spans : list

        Returns
        -------
        Band
        """
        columns = []
        tools = [s for s in spans if s.name == "tool"]
        for esc, span in zip(case.escalations, tools, strict=True):
            calls = [c for c in self.calls if c["span"] == span.context.span_id]
            columns.append(
                [
                    step(
                        "human",
                        f"To {esc.staff_name or 'nobody active'}",
                        "The case goes to the right active person, with the reason and the evidence.",
                        status="human",
                        sub=f"{esc.role}, {esc.priority}",
                        data_in={"reason": esc.reason, "evidence": esc.evidence},
                        data_out={
                            "staff_id": esc.staff_id,
                            "queue": esc.queue,
                            "erp_id": esc.erp_id,
                        },
                        code=workflow.Pipeline._escalation,
                        ms=span_ms(span),
                    ),
                    *erp_steps(calls),
                ]
            )
        return columns

    def _approval(self, card: PreviewCard, pipe: workflow.Pipeline) -> list[Step]:
        """Column for a card that waits for a person.

        Parameters
        ----------
        card : PreviewCard
        pipe : workflow.Pipeline

        Returns
        -------
        list[Step]
        """
        if card.blocked:
            return []
        column = [
            step(
                "human",
                "Waiting for approval",
                "A person looks at the card. You can play this person below.",
                status="human",
                sub=", ".join(card.required_roles),
                data_in=dict(card.params),
                data_out={"suggested": dict(card.suggested)},
                card={
                    "card_id": card.card_id,
                    "status": card.status,
                    "amount_usd": card.params.get("amount_usd"),
                    "suggested": next(iter(card.suggested.values()), None),
                },
                code=ToolBox.approve,
            )
        ]
        self.cards[card.card_id] = (card, column)
        self.tools = pipe.tools
        return column

    def act(self, request: CardRequest) -> None:
        """Approve, edit or commit a card and add the boxes.

        Parameters
        ----------
        request : CardRequest
        """
        card, column = self.cards[request.card_id]
        self.calls.clear()
        if request.action == "approve":
            column.append(self._approve(card, request.staff_id or ""))
        elif request.action == "edit":
            before = card.params.get("amount_usd")
            self.tools.edit(card, amount_usd=request.amount_usd)
            column.append(
                step(
                    "human",
                    "Amount changed",
                    "A person changes the card. Earlier approvals stay, but they are checked again at the commit.",
                    status="human",
                    sub=f"{before} to {request.amount_usd} USD",
                    data_in={"amount_usd": before},
                    data_out={"amount_usd": request.amount_usd},
                    code=ToolBox.edit,
                )
            )
        else:
            self.tools.commit(card)
            column += self._commit(card)
        self.used_calls += [f"{c['method']} {c['path']}" for c in self.calls]
        column[0]["card"].update(
            status=card.status, amount_usd=card.params.get("amount_usd")
        )

    def _approve(self, card: PreviewCard, staff_id: str) -> Step:
        """Try one approval.

        Parameters
        ----------
        card : PreviewCard
        staff_id : str

        Returns
        -------
        Step
        """
        try:
            self.tools.approve(card, staff_id)
            status, sub, out = "pass", f"By {staff_id}", dict(card.approvals)
        except PermissionError as exc:
            status, sub, out = "fail", f"{staff_id} may not approve", str(exc)
        return step(
            "human",
            "Approval",
            "Checks the person: active, right role, right region and allowed amount.",
            status=status,
            sub=sub,
            data_in={"staff_id": staff_id, "needed": list(card.required_roles)},
            data_out=out,
            code=ToolBox.approve,
        )

    def _commit(self, card: PreviewCard) -> list[Step]:
        """Boxes for the commit: rules again, then the ERP.

        Parameters
        ----------
        card : PreviewCard

        Returns
        -------
        list[Step]
        """
        reads = [c for c in self.calls if c["method"] == "GET"]
        writes = [c for c in self.calls if c["method"] == "POST"]
        done = card.status == "COMMITTED"
        rules = [rule_step(g) for g in card.gates]
        for rule in rules:
            rule["title"] += " (again)"
        return [
            *erp_steps(reads),
            *rules,
            step(
                "result",
                "Commit check",
                "All rules ran a second time, and the approvals were checked again. Only then the ERP is called.",
                status="pass" if done else "fail",
                sub="Allowed" if done else "Refused",
                data_in={"params": dict(card.params), "approvals": card.approvals},
                data_out={"status": card.status, "reasons": card.refusal},
                code=ToolBox.commit,
            ),
            *erp_steps(writes),
        ]

    def view(
        self, bands: list[Band] | None = None, used_calls: list[str] | None = None
    ) -> dict:
        """Everything the page needs.

        Parameters
        ----------
        bands : list[Band] | None, optional
            Defaults to the last live run.
        used_calls : list[str] | None, optional

        Returns
        -------
        dict
        """
        bands = self.bands if bands is None else bands
        used_calls = self.used_calls if used_calls is None else used_calls
        used = {
            s["title"].removesuffix(" (again)")
            for band in bands
            for column in band
            for s in column
            if s["kind"] == "rule"
        }
        return {
            "bands": bands,
            "endpoints": self.endpoints(used_calls),
            "unused_rules": [name for name in RULES if name not in used],
        }


app = FastAPI(title="Ticket Explorer")
explorer = Explorer()
lock = threading.Lock()


@app.get("/")
def page() -> FileResponse:
    """The page."""
    return FileResponse(HERE / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/api/setup")
def setup() -> dict:
    """Tickets, staff and whether a model is configured."""
    store = explorer.pipeline(False).store
    return {
        "tickets": [t.model_dump(mode="json") for t in explorer.tickets],
        "staff": [s.model_dump(mode="json") for s in store.all_staff()],
        "has_model": explorer.model is not None,
    }


@app.post("/api/parse")
def parse(request: ParseRequest) -> dict:
    """Turn an uploaded JSON, JSONL or EML file into a ticket."""
    try:
        if request.name.lower().endswith(".eml"):
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / Path(request.name).name
                path.write_text(request.text, encoding="utf-8")
                ticket, name = read_eml(path)
            explorer.names[ticket.ticket_id] = name
            return ticket.model_dump(mode="json")
        try:
            data = json.loads(request.text)
        except json.JSONDecodeError:
            data = json.loads(request.text.strip().splitlines()[0])
        if isinstance(data, list):
            data = data[0]
        return Ticket.model_validate(data).model_dump(mode="json")
    except (ValueError, IndexError, KeyError) as exc:
        raise HTTPException(400, f"This file is not a ticket: {exc}") from exc


@app.post("/api/run")
def run(request: RunRequest) -> dict:
    """Run one ticket."""
    try:
        ticket = Ticket.model_validate(request.ticket)
    except ValidationError as exc:
        raise HTTPException(400, f"The ticket is not complete: {exc}") from exc
    with lock:
        explorer.run(ticket, request.use_model and explorer.model is not None)
        return explorer.view()


@app.get("/api/replay/{ticket_id}")
def replay(ticket_id: str) -> dict:
    """The last run of a ticket in the Streamlit app, read from its trace file."""
    ticket = next((t for t in explorer.tickets if t.ticket_id == ticket_id), None)
    if ticket is None:
        raise HTTPException(404, "This ticket is not in the inbox.")
    path = config.TRACE_DIR / f"{ticket.ticket_id}.json"
    if not path.exists():
        raise HTTPException(
            404, "There is no saved run of this ticket. Run it in the main app first."
        )
    with lock:
        try:
            return explorer.replay(ticket, json.loads(path.read_text("utf-8")))
        except (ValueError, KeyError, TypeError, StopIteration) as exc:
            raise HTTPException(400, f"Cannot read {path.name}: {exc!r}") from exc


@app.post("/api/card")
def card(request: CardRequest) -> dict:
    """Approve, edit or commit a card."""
    with lock:
        if request.card_id not in explorer.cards:
            raise HTTPException(404, "This card belongs to an older run.")
        if request.action not in ("approve", "edit", "commit"):
            raise HTTPException(400, "Unknown action.")
        if request.action == "edit" and request.amount_usd is None:
            raise HTTPException(400, "The new amount is missing.")
        explorer.act(request)
        return explorer.view()


@app.post("/api/reset")
def reset() -> dict:
    """Empty the mock ERP."""
    with lock:
        explorer.reset()
    return {"ok": True}


if __name__ == "__main__":
    print(f"Ticket Explorer: http://127.0.0.1:{PORT}  (stop with Ctrl+C)")
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
