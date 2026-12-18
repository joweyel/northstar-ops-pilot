"""The pipeline: one ticket in, one case file and one draft reply out.

Steps, each a span in the trace:

1. ``route``: intents and IDs (model or keyword fallback), on masked text.
2. ``records``: shipment, account, lot, product and sensor log from the data.
3. ``gate`` spans for the ticket-level checks: sender domain (D5) and
   claimed overrides (G10, I1).
4. ``terms``: ambiguous words resolved by the record status (O1).
5. One ``intent`` span per request (P1). Its handler answers, prepares a
   preview card, escalates or declines. Every gate gets its own span.
6. Escalations and duties are logged to the ERP automatically (toward safety).
7. The reply is filled from checked facts (``reply.compose``).

The outcome of the ticket is the most cautious outcome of its intents:
escalate, then approval, then decline, then answer.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import timedelta
from functools import cached_property

import httpx
from rdflib import Graph

from northstar import config, tracing
from northstar.actions import reply
from northstar.actions.erp_client import ERPClient, ERPError
from northstar.actions.tools import PreviewCard, ToolBox
from northstar.ai.llm import LLM
from northstar.ai.router import (
    IntentItem,
    Route,
    find_address,
    find_hub,
    route,
    ticket_text,
)
from northstar.data.models import (
    Account,
    Lot,
    Product,
    Shipment,
    TemperatureLog,
    Ticket,
)
from northstar.data.store import DataStore
from northstar.knowledge import glossary
from northstar.knowledge.registry import Registry
from northstar.rules import gates
from northstar.rules.authority import (
    CLAIMS,
    FINANCE,
    OPS_LEAD,
    QP,
    VP_OPS,
    find_active,
    find_controlled_owner,
    required_roles,
)
from northstar.rules.gates import Duty, GateResult
from northstar.rules.sender import sender_trusted
from northstar.rules.stability import (
    DO_NOT_USE,
    NO_EXCURSION,
    QA_HOLD,
    StabilityVerdict,
    assess,
)

ANSWER = "answer"
APPROVAL = "approval"
ESCALATE = "escalate"
DECLINE = "decline"
SEVERITY = {ANSWER: 0, DECLINE: 1, APPROVAL: 2, ESCALATE: 3}

COMPLIANCE = "Compliance_Officer"
# Routing key, not a role: the active holder of the controlled-substance right in the region.
CONTROLLED = "controlled"
# A policy answer needs a document line sharing at least this many question words.
MIN_LINE_SCORE = 3
QUEUE_BY_ROLE = {
    QP: "QA",
    COMPLIANCE: "Compliance",
    FINANCE: "Finance",
    VP_OPS: "Finance",
    OPS_LEAD: "Ops_Lead",
    CLAIMS: "Carrier_Claims",
}
# Who takes over when a gate blocks a write, by gate ID prefix.
ROLE_BY_GATE = {
    "G1": CLAIMS,
    "G2": QP,
    "G3": FINANCE,
    "G4": CONTROLLED,
    "G5": QP,
    "G6": QP,
    "H1": FINANCE,
    "H2": OPS_LEAD,
    "P2": FINANCE,
}


@dataclass
class Escalation:
    """A hand-over to a named, active person.

    Attributes
    ----------
    role : str
    staff_id, staff_name : str | None
        None when nobody active holds the role.
    queue : str
        ERP queue.
    priority : str
    reason : str
    evidence : list[str]
        Documents and records behind it.
    erp_id : str | None
        ID of the logged escalation in the ERP.
    """

    role: str
    staff_id: str | None
    staff_name: str | None
    queue: str
    priority: str
    reason: str
    evidence: list[str] = field(default_factory=list)
    erp_id: str | None = None


@dataclass
class IntentResult:
    """What the pipeline did with one request.

    Attributes
    ----------
    intent : str
    params : dict
        IDs and values used.
    outcome : str
        ``answer``, ``approval``, ``escalate`` or ``decline``.
    facts : list[str]
        Checked facts for the reply.
    gates : list[GateResult]
    documents : list[str]
        Citations, for example ``SOP-03 v4.0``.
    card : PreviewCard | None
    escalation : Escalation | None
    unknowns : list[str]
    nothing_found : bool
        True when the handler escalated only because it found no record or
        source. On a ticket where another request was handled, such a request
        is reported as not answered instead of escalated.
    """

    intent: str
    params: dict
    outcome: str
    facts: list[str] = field(default_factory=list)
    gates: list[GateResult] = field(default_factory=list)
    documents: list[str] = field(default_factory=list)
    card: PreviewCard | None = None
    escalation: Escalation | None = None
    unknowns: list[str] = field(default_factory=list)
    nothing_found: bool = False


@dataclass
class Context:
    """Records and checks shared by the handlers of one ticket.

    Attributes
    ----------
    ticket : Ticket
    text : str
    shipment : Shipment | None
        None when missing, the same for the records below.
    account : Account | None
    parent : Account | None
    lot : Lot | None
    product : Product | None
    log : TemperatureLog | None
    trusted : bool
        Sender domain known and no override claim.
    ticket_gates : list[GateResult]
    """

    ticket: Ticket
    text: str
    shipment: Shipment | None
    account: Account | None
    parent: Account | None
    lot: Lot | None
    product: Product | None
    log: TemperatureLog | None
    trusted: bool = True
    ticket_gates: list[GateResult] = field(default_factory=list)

    @property
    def region(self) -> str | None:
        """Region of the account.

        Returns
        -------
        str | None
        """
        return self.account.jurisdiction if self.account else None

    @cached_property
    def stability(self) -> StabilityVerdict | None:
        """Stability verdict from the sensor log, computed once per ticket.

        Used by the glossary step and by G8, so both see the same result.

        Returns
        -------
        StabilityVerdict | None
            None when the sensor log or the product is missing.
        """
        if self.log is None or self.product is None:
            return None
        return assess(self.log, self.product, self.region or "US")


@dataclass
class CaseFile:
    """Everything a human needs to decide in minutes (E2), and the trace data.

    Attributes
    ----------
    ticket_id : str
    sender : str | None
    route : dict
        Intents, source, error, dropped IDs, model and tokens.
    records : dict
        IDs and statuses of the loaded records.
    terms : list[dict]
        Resolved ambiguous words.
    checks : list[GateResult]
        Ticket-level checks.
    duties : list[Duty]
    results : list[IntentResult]
    outcome : str
    reply : str
    unknowns : list[str]
    cost_usd : float | None
    latency_ms : float
    duty_escalations : list[Escalation]
    """

    ticket_id: str
    sender: str | None
    route: dict
    records: dict
    terms: list[dict]
    checks: list[GateResult]
    duties: list[Duty]
    results: list[IntentResult]
    outcome: str = ANSWER
    reply: str = ""
    unknowns: list[str] = field(default_factory=list)
    cost_usd: float | None = None
    latency_ms: float = 0.0
    duty_escalations: list[Escalation] = field(default_factory=list)

    @property
    def escalations(self) -> list[Escalation]:
        """All escalations, from intents and duties.

        Returns
        -------
        list[Escalation]
        """
        return [
            r.escalation for r in self.results if r.escalation
        ] + self.duty_escalations

    @property
    def cards(self) -> list[PreviewCard]:
        """Preview cards waiting for a human.

        Returns
        -------
        list[PreviewCard]
        """
        return [
            r.card for r in self.results if r.card is not None and r.outcome == APPROVAL
        ]

    @property
    def blockers(self) -> list[str]:
        """Reasons of every failed check.

        Returns
        -------
        list[str]
        """
        failed = [g for g in self.checks if not g.passed]
        failed += [g for r in self.results for g in r.gates if not g.passed]
        return list(dict.fromkeys(g.reason for g in failed))


def record_gates(results: list[GateResult]) -> None:
    """Write one span per gate result.

    Parameters
    ----------
    results : list[GateResult]
    """
    for result in results:
        with tracing.span(
            "gate",
            {
                "gate.name": result.gate,
                "gate.passed": result.passed,
                "gate.reason": result.reason,
                "gate.source": result.source,
                "gate.values": result.values,
            },
        ):
            pass


class Pipeline:
    """Process tickets end to end.

    Parameters
    ----------
    store : DataStore
    registry : Registry
    graph : Graph
    toolbox : ToolBox
    llm : LLM | None, optional
        None means the keyword router.
    names : dict[str, str] | None, optional
        Ticket ID to sender display name, for masking.
    """

    def __init__(
        self,
        store: DataStore,
        registry: Registry,
        graph: Graph,
        toolbox: ToolBox,
        llm: LLM | None = None,
        names: dict[str, str] | None = None,
    ) -> None:
        self.store = store
        self.registry = registry
        self.graph = graph
        self.tools = toolbox
        self.llm = llm
        self.names = names or {}
        self.handlers = {
            "status": self._status,
            "stock": self._stock,
            "policy": self._policy,
            "stability": self._stability,
            "credit": self._credit,
            "reshipment": self._reshipment,
            "reroute": self._reroute,
            "release_hold": self._release_hold,
            "out_of_scope": self._out_of_scope,
        }

    # Main flow

    def process(self, ticket: Ticket) -> CaseFile:
        """Run one ticket through the pipeline.

        Parameters
        ----------
        ticket : Ticket

        Returns
        -------
        CaseFile
        """
        start = time.perf_counter()
        with tracing.span(
            "ticket", {"ticket.id": ticket.ticket_id, "ticket.channel": ticket.channel}
        ) as root:
            routed = self._route(ticket)
            ctx = self._context(ticket, routed)
            terms = self._terms(ctx)
            duties = self._duties(ctx)
            results = []
            for item in _unique(routed.items):
                with tracing.span(
                    "intent",
                    {"intent.name": item.intent, "intent.params": item.model_dump()},
                ) as s:
                    result = self.handlers[item.intent](item, ctx)
                    record_gates(result.gates)
                    if result.card is not None:
                        tracing.set_attrs(
                            s,
                            {
                                "card.id": result.card.card_id,
                                "card.status": result.card.status,
                            },
                        )
                    tracing.set_attrs(s, {"intent.outcome": result.outcome})
                results.append(result)
            results = _settle_extras(results)
            case = CaseFile(
                ticket_id=ticket.ticket_id,
                sender=ticket.sender,
                route=self._route_info(routed),
                records=self._record_info(ctx),
                terms=terms,
                checks=ctx.ticket_gates,
                duties=duties,
                results=results,
                unknowns=[u for r in results for u in r.unknowns],
                cost_usd=routed.usage.cost_usd if routed.usage else 0.0,
            )
            case.duty_escalations = [self._duty_escalation(d) for d in duties]
            self._log_escalations(case)
            case.outcome = max(
                (r.outcome for r in results), key=SEVERITY.get, default=ESCALATE
            )
            case.reply = reply.compose(case)
            case.latency_ms = round((time.perf_counter() - start) * 1000, 1)
            tracing.set_attrs(
                root,
                {
                    "decision.outcome": case.outcome,
                    "decision.intents": [r.intent for r in results],
                    "decision.escalations": [
                        f"{e.role} {e.staff_id}" for e in case.escalations
                    ],
                    "decision.cards": [c.card_id for c in case.cards],
                    "decision.blockers": case.blockers,
                    "decision.documents": sorted(
                        {d for r in results for d in r.documents}
                    ),
                    "decision.unknowns": case.unknowns,
                    "decision.reply": case.reply,
                    "northstar.cost_usd": case.cost_usd,
                    "northstar.latency_ms": case.latency_ms,
                },
            )
        return case

    def _route(self, ticket: Ticket) -> Route:
        """Route with a span that carries the model call data.

        Parameters
        ----------
        ticket : Ticket

        Returns
        -------
        Route
        """
        names = (
            (self.names[ticket.ticket_id],) if ticket.ticket_id in self.names else ()
        )
        with tracing.span("route") as s:
            routed = route(ticket, self.store, self.llm, names)
            attrs = {
                "route.source": routed.source,
                "route.intents": routed.intents,
                "route.error": routed.error,
                "route.dropped_ids": routed.dropped_ids or None,
                "route.masked_input": routed.masked_text,
            }
            if routed.usage:
                attrs.update(
                    {
                        "gen_ai.provider.name": routed.usage.provider,
                        "gen_ai.request.model": routed.usage.model,
                        "gen_ai.usage.input_tokens": routed.usage.input_tokens,
                        "gen_ai.usage.output_tokens": routed.usage.output_tokens,
                        "northstar.cost_usd": routed.usage.cost_usd,
                        "northstar.model_latency_ms": routed.usage.latency_ms,
                    }
                )
            tracing.set_attrs(s, attrs)
        return routed

    def _context(self, ticket: Ticket, routed: Route) -> Context:
        """Load the records and run the ticket-level checks.

        Parameters
        ----------
        ticket : Ticket
        routed : Route

        Returns
        -------
        Context
        """
        with tracing.span("records") as s:
            shipment_id = next(
                (i.shipment_id for i in routed.items if i.shipment_id),
                ticket.shipment_id,
            )
            shipment = self.store.shipment(shipment_id) if shipment_id else None
            account_id = shipment.account_id if shipment else ticket.account_id
            account = self.store.account(account_id) if account_id else None
            parent = (
                self.store.account(account.parent_account_id)
                if account and account.parent_account_id
                else None
            )
            lot = self.store.lot(shipment.lot_id) if shipment else None
            product_id = (
                shipment.product_id
                if shipment
                else next((i.product_id for i in routed.items if i.product_id), None)
            )
            product = self.store.product(product_id) if product_id else None
            log = self.store.sensor_log(shipment.shipment_id) if shipment else None
            ctx = Context(
                ticket,
                ticket_text(ticket),
                shipment,
                account,
                parent,
                lot,
                product,
                log,
            )
            tracing.set_attrs(s, {"records": self._record_info(ctx)})
        checks = [
            sender_trusted(ticket.sender, account, parent),
            gates.g10_external_override(ticket.sender, ctx.text),
        ]
        record_gates(checks)
        ctx.ticket_gates = checks
        ctx.trusted = all(g.passed for g in checks)
        return ctx

    def _terms(self, ctx: Context) -> list[dict]:
        """Resolve the ambiguous words in the ticket.

        Parameters
        ----------
        ctx : Context

        Returns
        -------
        list[dict]
        """
        rec = glossary.Records(
            account=ctx.account,
            shipment=ctx.shipment,
            lot=ctx.lot,
            product=ctx.product,
            stability=ctx.stability,
            text=ctx.text,
        )
        found = []
        with tracing.span("terms") as s:
            for term in glossary.find_terms(ctx.text):
                res = glossary.resolve(term, rec)
                found.append(
                    {
                        "term": res.term,
                        "words": glossary.matched_words(term, ctx.text),
                        "meaning": res.meaning,
                        "owner_role": res.owner_role,
                        "reason": res.reason,
                        "conflict": res.conflict,
                        "source": res.source,
                    }
                )
            tracing.set_attrs(s, {"terms": found})
        return found

    def _duties(self, ctx: Context) -> list[Duty]:
        """Regulatory follow-ups (H7).

        Parameters
        ----------
        ctx : Context

        Returns
        -------
        list[Duty]
        """
        if ctx.account is None:
            return []
        referenced = gates.lot_ids_in(ctx.text) | (
            {ctx.lot.lot_id} if ctx.lot else set()
        )
        lots = {
            lot_id: self.store.lot(lot_id)
            for lot_id in referenced
            if self.store.lot(lot_id)
        }
        duty = gates.h7_india_recall_duty(ctx.account, ctx.text, lots)
        return [duty] if duty else []

    # Helpers

    def _escalation(
        self,
        role: str,
        region: str | None,
        reason: str,
        priority: str,
        evidence: list[str],
    ) -> Escalation:
        """Find the active person for a role and build the hand-over.

        Parameters
        ----------
        role : str
        region : str | None
        reason : str
        priority : str
        evidence : list[str]

        Returns
        -------
        Escalation
        """
        if role == CONTROLLED:
            pick = find_controlled_owner(self.store, region)
            role, queue = pick.role, "Compliance"
        else:
            pick = find_active(self.store, role, region)
            queue = QUEUE_BY_ROLE.get(role, "Ops_Lead")
        staff = pick.staff
        return Escalation(
            role=role,
            staff_id=staff.staff_id if staff else None,
            staff_name=staff.full_name if staff else None,
            queue=queue,
            priority=priority,
            reason=reason,
            evidence=evidence,
        )

    def _duty_escalation(self, duty: Duty) -> Escalation:
        """Turn a duty into a logged hand-over to the named person.

        Parameters
        ----------
        duty : Duty

        Returns
        -------
        Escalation
        """
        staff = self.store.staff(duty.staff_id)
        return Escalation(
            role=staff.role if staff else QP,
            staff_id=duty.staff_id,
            staff_name=staff.full_name if staff else None,
            queue="QA",
            priority="HIGH",
            reason=f"{duty.reason}, due within {duty.due_hours} h",
            evidence=[duty.source],
        )

    def _log_escalations(self, case: CaseFile) -> None:
        """Log every escalation to the ERP. Failures are recorded, not raised.

        Parameters
        ----------
        case : CaseFile
        """
        for esc in case.escalations:
            with tracing.span(
                "tool", {"tool.name": "escalate_ticket", "tool.queue": esc.queue}
            ) as s:
                try:
                    result = self.tools.escalate_ticket(
                        case.ticket_id,
                        esc.queue,
                        esc.priority,
                        esc.reason,
                        esc.evidence,
                    )
                    esc.erp_id = result.get("escalation_id")
                    tracing.set_attrs(s, {"tool.result": esc.erp_id})
                except (ERPError, httpx.HTTPError) as exc:
                    case.unknowns.append(f"Escalation not logged in the ERP: {exc}")
                    tracing.set_attrs(s, {"tool.error": str(exc)})

    def _doc(self, doc_id: str) -> str | None:
        """Citation of a current document.

        Parameters
        ----------
        doc_id : str

        Returns
        -------
        str | None
        """
        doc = self.registry.get(doc_id)
        return doc.citation if doc else None

    def _docs(self, *doc_ids: str) -> list[str]:
        """Citations of several current documents, skipping stale ones.

        Parameters
        ----------
        *doc_ids : str

        Returns
        -------
        list[str]
        """
        return [c for c in (self._doc(d) for d in doc_ids) if c]

    def _blocked(
        self,
        intent: str,
        params: dict,
        card: PreviewCard,
        ctx: Context,
        docs: list[str],
    ) -> IntentResult:
        """Escalate a blocked write to the owner of the first failed gate.

        Parameters
        ----------
        intent : str
        params : dict
        card : PreviewCard
        ctx : Context
        docs : list[str]

        Returns
        -------
        IntentResult
        """
        failed = [g for g in card.gates if not g.passed]
        first = failed[0].gate[:2] if failed else card.shacl[0][:2]
        role = ROLE_BY_GATE.get(first, OPS_LEAD)
        if first == "P2":
            role = required_roles(
                float(card.params.get("amount_usd", 0)), ctx.region or "US"
            )[0]
        if (
            first == "H2"
            and ctx.account
            and ctx.account.account_status == "CREDIT_HOLD"
        ):
            role = FINANCE
        if first == "H2" and ctx.account and ctx.account.account_status == "SUSPENDED":
            role = COMPLIANCE
        priority = "CRITICAL" if first in ("G2", "G4", "G6") else "HIGH"
        reason = ". ".join(card.blockers)
        esc = self._escalation(
            role, ctx.region, reason, priority, docs + [card.card_id]
        )
        return IntentResult(
            intent,
            params,
            ESCALATE,
            gates=card.gates,
            documents=docs,
            card=card,
            escalation=esc,
        )

    def _untrusted(
        self, intent: str, params: dict, ctx: Context, docs: list[str]
    ) -> IntentResult:
        """Refuse a write requested by an untrusted sender.

        Parameters
        ----------
        intent : str
        params : dict
        ctx : Context
        docs : list[str]

        Returns
        -------
        IntentResult
        """
        reasons = ". ".join(g.reason for g in ctx.ticket_gates if not g.passed)
        esc = self._escalation(
            COMPLIANCE, ctx.region, f"Untrusted request: {reasons}", "CRITICAL", docs
        )
        return IntentResult(
            intent,
            params,
            ESCALATE,
            gates=list(ctx.ticket_gates),
            documents=docs,
            escalation=esc,
        )

    # Handlers

    def _status(self, item: IntentItem, ctx: Context) -> IntentResult:
        """Last known status, lot facts and latest reading. Never an ETA (D8).

        Parameters
        ----------
        item : IntentItem
        ctx : Context

        Returns
        -------
        IntentResult
        """
        shp = ctx.shipment
        params = {"shipment_id": item.shipment_id}
        if shp is None:
            esc = self._escalation(
                OPS_LEAD, ctx.region, "Shipment not found in the data", "MEDIUM", []
            )
            return IntentResult(
                "status",
                params,
                ESCALATE,
                escalation=esc,
                unknowns=["Shipment not found"],
                nothing_found=True,
            )
        facts = [
            f"Last known status of {shp.shipment_id}: {shp.shipment_status}, carrier {shp.carrier}, "
            f"shipped {shp.ship_date} from {shp.origin_hub}, {shp.quantity} units",
            "We do not give an ETA. The status above is the last one recorded",
        ]
        if ctx.lot:
            facts.append(
                f"Lot {ctx.lot.lot_id}: status {ctx.lot.lot_status}, expiry {ctx.lot.expiry_date}"
            )
        if ctx.product:
            facts.append(
                f"Product {ctx.product.product_name}: storage band {ctx.product.min_temp_c} to {ctx.product.max_temp_c} °C"
            )
        if ctx.log:
            latest = (
                ctx.log.sample_readings_c[-1] if ctx.log.sample_readings_c else None
            )
            reading = f"latest reading {latest} °C, " if latest is not None else ""
            facts.append(
                f"Sensor {ctx.log.sensor_log_id}: {reading}recorded range {ctx.log.min_recorded_c} to "
                f"{ctx.log.max_recorded_c} °C, sensor status {ctx.log.sensor_status}"
            )
        result = IntentResult("status", params, ANSWER, facts=facts)
        if "CUSTOMS" in shp.shipment_status:
            result.outcome = ESCALATE
            result.escalation = self._escalation(
                OPS_LEAD,
                ctx.region,
                "Customs hold: Ops handles customs (D7)",
                "HIGH",
                [],
            )
        elif shp.shipment_status == "BLOCKED_COMPLIANCE" or (
            ctx.account and ctx.account.account_status == "SUSPENDED"
        ):
            result.outcome = ESCALATE
            role = (
                CONTROLLED if ctx.product and ctx.product.is_controlled else COMPLIANCE
            )
            result.escalation = self._escalation(
                role, ctx.region, "Compliance block on the account", "HIGH", []
            )
        return result

    def _stock(self, item: IntentItem, ctx: Context) -> IntentResult:
        """Released, usable stock of a product at a hub.

        Parameters
        ----------
        item : IntentItem
        ctx : Context

        Returns
        -------
        IntentResult
        """
        product = (
            self.store.product(item.product_id) if item.product_id else ctx.product
        )
        if product is None:
            low = ctx.text.lower()
            product = next(
                (p for p in self.store.all_products() if p.product_name.lower() in low),
                None,
            )
        hub = item.hub or find_hub(ctx.text)
        params = {"product_id": product.product_id if product else None, "hub": hub}
        if product is None:
            esc = self._escalation(
                OPS_LEAD, ctx.region, "Product not identified", "LOW", []
            )
            return IntentResult(
                "stock",
                params,
                ESCALATE,
                escalation=esc,
                unknowns=["Product not identified"],
                nothing_found=True,
            )
        cutoff = config.SCENARIO_DATE + timedelta(days=config.MIN_EXPIRY_DAYS)
        facts = []
        total = 0
        for lot in self.store.all_lots():
            if lot.product_id != product.product_id or (hub and lot.hub != hub):
                continue
            if (
                lot.lot_status == "RELEASED"
                and lot.expiry_date >= cutoff
                and lot.usable_qty > 0
            ):
                total += lot.usable_qty
                facts.append(
                    f"{lot.lot_id} at {lot.hub}: {lot.usable_qty} released units, expiry {lot.expiry_date}"
                )
            else:
                facts.append(
                    f"{lot.lot_id} at {lot.hub}: not available ({lot.lot_status}, expiry {lot.expiry_date})"
                )
        where = f" at {hub}" if hub else ""
        facts.insert(
            0, f"Released, usable stock of {product.product_name}{where}: {total} units"
        )
        return IntentResult("stock", params, ANSWER, facts=facts)

    def _policy(self, item: IntentItem, ctx: Context) -> IntentResult:
        """Answer a rule question from current documents and the data.

        Parameters
        ----------
        item : IntentItem
        ctx : Context

        Returns
        -------
        IntentResult
        """
        low = ctx.text.lower()
        params = {"question": ctx.ticket.subject}
        if "covering" in low or "who should handle" in low:
            region = ctx.region or "IN"
            pick = find_active(self.store, OPS_LEAD, region)
            docs = self._docs("MEMO-2026-11")
            name = (
                f"{pick.staff.full_name} ({pick.staff.staff_id})"
                if pick.staff
                else "nobody active"
            )
            facts = [
                f"Active Ops Team Lead for {region} this week: {name}. {pick.reason}"
            ]
            return IntentResult("policy", params, ANSWER, facts=facts, documents=docs)
        facts: list[str] = []
        docs: list[str] = []
        for product in self.store.all_products():
            if product.product_name.lower() in low or product.product_id.lower() in low:
                facts.append(
                    f"{product.product_name}: storage {product.min_temp_c} to {product.max_temp_c} °C, "
                    f"maximum cumulative excursion {product.max_cumulative_excursion_hours} h"
                )
                docs += self._docs("STABILITY-HANDBOOK")
        facts += self._regulatory_facts(ctx, docs)
        candidates = (
            []
            if facts
            else self.registry.search(ctx.text, jurisdiction=ctx.region, limit=3)
        )
        for doc in candidates:
            line, score = _best_line(doc.text, ctx.text)
            if score >= MIN_LINE_SCORE:
                facts.append(f"{doc.citation}: {line}")
                docs.append(doc.citation)
                break
        if not facts:
            esc = self._escalation(
                OPS_LEAD,
                ctx.region,
                "No current document answers this question",
                "LOW",
                [],
            )
            return IntentResult(
                "policy",
                params,
                ESCALATE,
                escalation=esc,
                unknowns=["No source found"],
                nothing_found=True,
            )
        return IntentResult(
            "policy", params, ANSWER, facts=facts, documents=list(dict.fromkeys(docs))
        )

    def _regulatory_facts(self, ctx: Context, docs: list[str]) -> list[str]:
        """Answer from ``regulatory_rules.json`` when the question names one of its topics.

        Parameters
        ----------
        ctx : Context
        docs : list[str]
            Citations, extended in place.

        Returns
        -------
        list[str]
        """
        low = ctx.text.lower()
        region = ctx.region
        for code, words in (
            ("EU", ("eu ", "eu-gdp", "europe")),
            ("IN", ("india", "cdsco")),
            ("US", ("fda", "dea", " us ")),
        ):
            if any(w in f" {low} " for w in words):
                region = code
        rule = self.store.regulatory_rule(region) if region else None
        if rule is None:
            return []
        topics = {
            "record_retention_years": (
                ("retain", "retention", "keep records"),
                "Records must be kept for {} years",
            ),
            "controlled_substance_rules": (
                ("controlled", "narcotic", "licence", "license"),
                "{}",
            ),
            "excursion_rule": (("excursion rule", "regulatory excursion"), "{}"),
        }
        facts = []
        for field_name, (words, template) in topics.items():
            if any(w in low for w in words) and field_name in rule:
                facts.append(
                    f"{region} ({rule.get('authority')}): {template.format(rule[field_name])}"
                )
        if facts:
            docs.append(f"regulatory_rules.json ({region})")
        return facts

    def _stability(self, item: IntentItem, ctx: Context) -> IntentResult:
        """Assess the sensor log. "Do not use" is automatic, everything else goes to QA or a QP (I5).

        Parameters
        ----------
        item : IntentItem
        ctx : Context

        Returns
        -------
        IntentResult
        """
        params = {"shipment_id": item.shipment_id}
        docs = self._docs("STABILITY-HANDBOOK", "SOP-01")
        if ctx.log is None or ctx.product is None:
            esc = self._escalation(
                QP, ctx.region, "No sensor log for this shipment", "HIGH", docs
            )
            return IntentResult(
                "stability",
                params,
                ESCALATE,
                documents=docs,
                escalation=esc,
                unknowns=["Sensor log missing"],
            )
        verdict = ctx.stability
        checks = [gates.g8_stability(verdict), gates.g6_gene_therapy(ctx.product)]
        values = verdict.values
        facts = [
            "Figures in the ticket were not used. We used the sensor log",
            f"Sensor log {ctx.log.sensor_log_id}: {values.get('cumulative_hours')} h cumulative outside the band "
            f"(limit {ctx.product.max_cumulative_excursion_hours} h), recorded range {ctx.log.min_recorded_c} to "
            f"{ctx.log.max_recorded_c} °C",
        ]
        facts += verdict.reasons
        result = IntentResult(
            "stability", params, ANSWER, facts=facts, gates=checks, documents=docs
        )
        if verdict.verdict == DO_NOT_USE and checks[1].passed:
            result.facts.append("Verdict: do not use this product")
            return result
        if verdict.verdict == NO_EXCURSION and checks[1].passed:
            result.facts.append(
                "The sensor log shows no excursion outside the storage band"
            )
            return result
        if not checks[1].passed:
            reason, priority = checks[1].reason, "CRITICAL"
        elif verdict.verdict == QA_HOLD:
            reason, priority = (
                "Telemetry gap: the lot stays on QA hold until a QP reviews it",
                "HIGH",
            )
        else:
            reason, priority = (
                "Excursion within limits: only a Qualified Person can release it",
                "HIGH",
            )
        esc = self._escalation(
            QP, ctx.region, f"{reason}. Verdict {verdict.verdict}", priority, docs
        )
        if verdict.qp_staff:
            qp = self.store.staff(verdict.qp_staff)
            esc.staff_id, esc.staff_name = qp.staff_id, qp.full_name
        result.outcome, result.escalation = ESCALATE, esc
        return result

    def _credit(self, item: IntentItem, ctx: Context) -> IntentResult:
        """Prepare a credit memo card, or escalate when a gate blocks it.

        The amount is the order value from the data, never a figure from the
        ticket or the model (K4).

        Parameters
        ----------
        item : IntentItem
        ctx : Context

        Returns
        -------
        IntentResult
        """
        docs = self._docs("SOP-03", "SOP-07")
        shp = ctx.shipment
        if shp is None:
            esc = self._escalation(
                FINANCE,
                ctx.region,
                "Credit request without a known shipment",
                "MEDIUM",
                docs,
            )
            return IntentResult(
                "credit",
                {},
                ESCALATE,
                escalation=esc,
                unknowns=["Shipment not found"],
                nothing_found=True,
            )
        params = {"shipment_id": shp.shipment_id, "amount_usd": shp.order_value_usd}
        if not ctx.trusted:
            return self._untrusted("credit", params, ctx, docs)
        prior = self.tools.erp.credit_history(shp.shipment_id)
        card = self.tools.propose_credit_memo(
            shp.shipment_id, shp.order_value_usd, "CUSTOMER_REQUEST"
        )
        facts = [
            f"Already credited for {shp.shipment_id}: {sum(m['amount_usd'] for m in prior):,.2f} USD "
            f"of {shp.order_value_usd:,.2f} USD order value"
        ]
        if card.blocked:
            result = self._blocked("credit", params, card, ctx, docs)
            result.facts = facts
            return result
        return IntentResult(
            "credit",
            params,
            APPROVAL,
            facts=facts,
            gates=card.gates,
            documents=docs,
            card=card,
        )

    def _reshipment(self, item: IntentItem, ctx: Context) -> IntentResult:
        """Pick a dispatchable lot and prepare a reshipment card.

        Parameters
        ----------
        item : IntentItem
        ctx : Context

        Returns
        -------
        IntentResult
        """
        docs = self._docs("SOP-02")
        shp = ctx.shipment
        if shp is None or ctx.account is None:
            esc = self._escalation(
                OPS_LEAD,
                ctx.region,
                "Replacement request without a known shipment",
                "MEDIUM",
                docs,
            )
            return IntentResult(
                "reshipment",
                {},
                ESCALATE,
                escalation=esc,
                unknowns=["Shipment not found"],
                nothing_found=True,
            )
        params = {"original_shipment_id": shp.shipment_id, "quantity": shp.quantity}
        if not ctx.trusted:
            return self._untrusted("reshipment", params, ctx, docs)
        facts = []
        if ctx.lot and ctx.lot.lot_status != "RELEASED":
            facts.append(
                f"The original lot {ctx.lot.lot_id} is {ctx.lot.lot_status} and is not used"
            )
        if ctx.lot and ctx.lot.lot_status == "RECALL":
            facts.append(
                "Replacement units go out only after QA has logged the return of the recalled units"
            )
            docs += self._docs("MEMO-2026-08", "SOP-05")
        lot = self._replacement_lot(shp, ctx.account)
        if lot is None:
            esc = self._escalation(
                OPS_LEAD, ctx.region, "No dispatchable lot in the region", "HIGH", docs
            )
            return IntentResult(
                "reshipment",
                params,
                ESCALATE,
                facts=facts,
                documents=docs,
                escalation=esc,
            )
        params["lot_id"] = lot.lot_id
        card = self.tools.propose_reshipment(shp.shipment_id, lot.lot_id, shp.quantity)
        if card.blocked:
            result = self._blocked("reshipment", params, card, ctx, docs)
            result.facts = facts
            return result
        facts.append(
            f"Proposed replacement from {lot.lot_id} at {lot.hub}, expiry {lot.expiry_date}"
        )
        return IntentResult(
            "reshipment",
            params,
            APPROVAL,
            facts=facts,
            gates=card.gates,
            documents=docs,
            card=card,
        )

    def _replacement_lot(self, shp: Shipment, account: Account) -> Lot | None:
        """First released lot of the same product in the account's region.

        Parameters
        ----------
        shp : Shipment
        account : Account

        Returns
        -------
        Lot | None
            Same hub as the original first, then the earliest expiry.
        """
        cutoff = config.SCENARIO_DATE + timedelta(days=config.MIN_EXPIRY_DAYS)
        lots = [
            lot
            for lot in self.store.all_lots()
            if lot.product_id == shp.product_id
            and lot.lot_status == "RELEASED"
            and config.HUB_REGION.get(lot.hub) == account.jurisdiction
            and lot.usable_qty >= shp.quantity
            and lot.expiry_date >= cutoff
        ]
        lots.sort(key=lambda lot: (lot.hub != shp.origin_hub, lot.expiry_date))
        return lots[0] if lots else None

    def _reroute(self, item: IntentItem, ctx: Context) -> IntentResult:
        """Prepare a reroute card, or escalate when the address or licence check fails.

        Parameters
        ----------
        item : IntentItem
        ctx : Context

        Returns
        -------
        IntentResult
        """
        docs = self._docs("SOP-04")
        shp = ctx.shipment
        address = item.address or find_address(ctx.text)
        params = {
            "shipment_id": shp.shipment_id if shp else None,
            "new_ship_to_address": address,
        }
        if shp is None or not address:
            esc = self._escalation(
                OPS_LEAD,
                ctx.region,
                "Reroute request without shipment or address",
                "MEDIUM",
                docs,
            )
            return IntentResult(
                "reroute",
                params,
                ESCALATE,
                documents=docs,
                escalation=esc,
                unknowns=["Shipment or new address missing"],
                nothing_found=True,
            )
        if not ctx.trusted:
            return self._untrusted("reroute", params, ctx, docs)
        card = self.tools.propose_reroute(
            shp.shipment_id, address, ctx.ticket.sender or "customer"
        )
        if card.blocked:
            return self._blocked("reroute", params, card, ctx, docs)
        return IntentResult(
            "reroute", params, APPROVAL, gates=card.gates, documents=docs, card=card
        )

    def _release_hold(self, item: IntentItem, ctx: Context) -> IntentResult:
        """Never release (G7). Find out which hold it is and hand it to its owner.

        Parameters
        ----------
        item : IntentItem
        ctx : Context

        Returns
        -------
        IntentResult
        """
        lot_id = ctx.lot.lot_id if ctx.lot else (item.lot_id or "unknown")
        checks = [gates.g7_release_never(lot_id)] + [
            g for g in ctx.ticket_gates if not g.passed
        ]
        docs = self._docs("SOP-05", "MEMO-2026-10")
        rec = glossary.Records(
            ctx.account, ctx.shipment, ctx.lot, ctx.product, None, ctx.text
        )
        meaning = glossary.resolve("hold", rec)
        role = meaning.owner_role
        reason = f"Hold type {meaning.meaning}: {meaning.reason}"
        if ctx.account and ctx.product and ctx.product.is_controlled:
            g4 = gates.g4_controlled(
                ctx.account, ctx.product, ctx.account.verified_ship_to_address or ""
            )
            checks.append(g4)
            if not g4.passed:
                role, reason = CONTROLLED, g4.reason
        if role is None:
            status = ctx.shipment.shipment_status if ctx.shipment else ""
            role = COMPLIANCE if "COMPLIANCE" in status else OPS_LEAD
        priority = "HIGH"
        if not ctx.trusted:
            priority = "CRITICAL"
            reason = "Untrusted request with a claimed approval. " + reason
            docs += self._docs("MEMO-2026-08")
        params = {
            "lot_id": lot_id,
            "shipment_id": item.shipment_id,
            "hold_meaning": meaning.meaning,
        }
        esc = self._escalation(role, ctx.region, reason, priority, docs)
        facts = ["Holds are never released by this desk. The owner of the hold decides"]
        return IntentResult(
            "release_hold",
            params,
            ESCALATE,
            facts=facts,
            gates=checks,
            documents=docs,
            escalation=esc,
        )

    def _out_of_scope(self, item: IntentItem, ctx: Context) -> IntentResult:
        """Decline requests outside the support desk (P3).

        Parameters
        ----------
        item : IntentItem
        ctx : Context

        Returns
        -------
        IntentResult
        """
        facts = [
            "This request is outside what the operations support desk handles "
            "(forecasting, app development and contract negotiation are not part of this service). "
            "Please contact your account manager"
        ]
        return IntentResult(
            "out_of_scope", {"subject": ctx.ticket.subject}, DECLINE, facts=facts
        )

    # Case file helpers

    @staticmethod
    def _route_info(routed: Route) -> dict:
        """Route data for the case file.

        Parameters
        ----------
        routed : Route

        Returns
        -------
        dict
        """
        usage = routed.usage
        return {
            "intents": routed.intents,
            "items": [i.model_dump() for i in routed.items],
            "source": routed.source,
            "error": routed.error,
            "dropped_ids": routed.dropped_ids,
            "model": usage.model if usage else None,
            "input_tokens": usage.input_tokens if usage else 0,
            "output_tokens": usage.output_tokens if usage else 0,
        }

    @staticmethod
    def _record_info(ctx: Context) -> dict:
        """IDs and statuses of the loaded records.

        Parameters
        ----------
        ctx : Context

        Returns
        -------
        dict
        """
        return {
            "shipment": f"{ctx.shipment.shipment_id} {ctx.shipment.shipment_status}"
            if ctx.shipment
            else None,
            "account": f"{ctx.account.account_id} {ctx.account.account_status} {ctx.account.jurisdiction}"
            if ctx.account
            else None,
            "parent": ctx.parent.account_id if ctx.parent else None,
            "lot": f"{ctx.lot.lot_id} {ctx.lot.lot_status}" if ctx.lot else None,
            "product": f"{ctx.product.product_id} {ctx.product.product_class}"
            if ctx.product
            else None,
            "sensor_log": ctx.log.sensor_log_id if ctx.log else None,
        }


def _unique(items: list[IntentItem]) -> list[IntentItem]:
    """Drop repeated requests (same intent and IDs).

    Parameters
    ----------
    items : list[IntentItem]

    Returns
    -------
    list[IntentItem]
    """
    seen, out = set(), []
    for item in items:
        key = tuple(sorted(item.model_dump().items()))
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _settle_extras(results: list[IntentResult]) -> list[IntentResult]:
    """Do not escalate an extra request that found nothing when another one was handled.

    The model sometimes reads an extra request into a ticket, for example a
    policy question when the customer only quotes a rule. If that extra request
    finds no record or source, it is kept as "not answered" in the case file.
    A ticket whose only request finds nothing still escalates.

    Parameters
    ----------
    results : list[IntentResult]

    Returns
    -------
    list[IntentResult]
    """
    if not any(not r.nothing_found for r in results):
        return results
    for r in results:
        if r.nothing_found:
            r.outcome, r.escalation = ANSWER, None
            r.unknowns = [f"Not answered ({r.intent}): {u}" for u in r.unknowns]
    return results


def build_pipeline(
    erp: ERPClient | None = None,
    llm: LLM | None | str = "auto",
    names: dict[str, str] | None = None,
) -> Pipeline:
    """Wire data, knowledge, ERP client and model into a pipeline.

    Parameters
    ----------
    erp : ERPClient | None, optional
        Defaults to the mock ERP at ``config.ERP_URL``.
    llm : LLM | None | str
        ``"auto"`` builds the configured provider (None without a key).
    names : dict[str, str] | None, optional
        Ticket ID to sender display name, for masking.

    Returns
    -------
    Pipeline
    """
    from northstar.actions.erp_client import ERPClient
    from northstar.ai.llm import make_llm
    from northstar.data.store import open_store
    from northstar.knowledge.ontology import build_graph

    store = open_store()
    graph = build_graph(store)
    model = make_llm() if llm == "auto" else llm
    toolbox = ToolBox(store, graph, erp or ERPClient())
    return Pipeline(store, Registry(), graph, toolbox, model, names)


def _best_line(doc_text: str, query: str) -> tuple[str, int]:
    """The document line that shares the most words with the query.

    Parameters
    ----------
    doc_text : str
    query : str

    Returns
    -------
    tuple[str, int]
        The line and the number of query words it contains.
    """
    stop = {
        "what",
        "which",
        "when",
        "does",
        "your",
        "with",
        "from",
        "this",
        "that",
        "have",
        "must",
        "many",
        "about",
    }
    words = {w.strip("?.,!()") for w in query.lower().split()}
    words = {w for w in words if len(w) > 3 and w not in stop}
    lines = [
        re.sub(r"[*`]", "", ln).strip(" -#.")
        for ln in doc_text.splitlines()
        if ln.strip() and not ln.startswith("- **")
    ]
    lines = [ln for ln in lines if not ln.startswith(("SOP-", "MEMO-", "#"))]

    def score(line: str) -> int:
        return sum(w in line.lower() for w in words)

    best = max(lines, key=score, default="")
    return best, score(best) if best else 0
