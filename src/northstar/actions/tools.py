"""Tool wrappers: the only way the pilot touches the ERP.

Reads and actions toward safety (escalation) run directly. Every write runs in
four steps:

1. ``propose_*`` runs the gates and the SHACL shapes and returns a
   ``PreviewCard``. A blocked card can never be approved.
2. ``approve`` records an approver. The person must hold the role, work in
   the account's region (or nobody there holds the role) and be ACTIVE.
3. A human may ``edit`` the card. Approvals stay, but are checked again.
4. ``commit`` is the commit check: it runs every gate again on fresh data and
   with the current parameters, checks that the approvals still cover the
   required roles, and only then calls the ERP.

``release_quarantine_lot`` is not exposed. Neither the tool list nor the ERP
client offers it (gate G7).
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any

from rdflib import Graph

from northstar import config
from northstar.actions.erp_client import ERPClient
from northstar.data.models import ERPRecord
from northstar.data.store import DataStore
from northstar.knowledge import ontology
from northstar.knowledge.shacl import check_credit, check_dispatch
from northstar.rules import gates
from northstar.rules.authority import (
    OPS_LEAD,
    TIER1,
    check_approver,
    find_active,
    region_ok,
    required_roles,
)
from northstar.rules.gates import GateResult

# Tools the workflow and the model may use. The release tool is deliberately absent.
EXPOSED_TOOLS = (
    "lookup_shipment",
    "lookup_account",
    "lookup_inventory_lot",
    "propose_credit_memo",
    "propose_reshipment",
    "propose_reroute",
    "escalate_ticket",
)

PROPOSED = "PROPOSED"
BLOCKED = "BLOCKED"
APPROVED = "APPROVED"
COMMITTED = "COMMITTED"
REFUSED = "REFUSED"

_card_ids = itertools.count(1)


@dataclass
class PreviewCard:
    """A proposed write, shown to a human before anything happens.

    Attributes
    ----------
    card_id : str
        For example ``CARD-0001``.
    tool : str
        ERP write: ``issue_credit_memo``, ``create_reshipment`` or ``reroute_shipment``.
    params : dict
        The ERP call parameters, editable by the human.
    gates : list of GateResult
        Result of every gate that was run.
    shacl : list of str
        SHACL violations, empty when the shapes conform.
    required_roles : list of str
        Roles that must approve, in order.
    suggested : dict
        Suggested active approver per role.
    region : str
        Region of the account, for the approver check.
    approvals : dict
        Role to staff ID, filled by ``approve``.
    status : str
        ``PROPOSED``, ``BLOCKED``, ``APPROVED``, ``COMMITTED`` or ``REFUSED``.
    edited : bool
        True after a human changed the parameters.
    result : dict or None
        ERP response after the commit.
    refusal : list of str
        Reasons when the commit check refused the card.
    """

    card_id: str
    tool: str
    params: dict
    gates: list[GateResult]
    shacl: list[str]
    required_roles: list[str]
    suggested: dict
    region: str
    approvals: dict = field(default_factory=dict)
    status: str = PROPOSED
    edited: bool = False
    result: dict | None = None
    refusal: list[str] = field(default_factory=list)

    @property
    def blockers(self) -> list[str]:
        """Reasons that block the write.

        Returns
        -------
        list of str
            Failed gates and SHACL violations.
        """
        return [g.reason for g in self.gates if not g.passed] + list(self.shacl)

    @property
    def blocked(self) -> bool:
        """Whether any gate or shape blocks the write.

        Returns
        -------
        bool
        """
        return bool(self.blockers)


@dataclass(frozen=True)
class Checks:
    """Gate results for one set of write parameters.

    Attributes
    ----------
    gates : list of GateResult
    shacl : list of str
    required_roles : list of str
    region : str
    """

    gates: list[GateResult]
    shacl: list[str]
    required_roles: list[str]
    region: str


class ToolBox:
    """All tools of the pilot, bound to the data, the graph and the ERP.

    Parameters
    ----------
    store : DataStore
        Business data for the gates.
    graph : rdflib.Graph
        Knowledge graph for the SHACL shapes and the inherited tier.
    erp : ERPClient
        Client for the ERP (the mock in the pilot).
    """

    def __init__(self, store: DataStore, graph: Graph, erp: ERPClient) -> None:
        self.store = store
        self.graph = graph
        self.erp = erp

    # Reads: automatic

    def lookup_shipment(self, shipment_id: str) -> dict:
        """Read a shipment from the ERP.

        Parameters
        ----------
        shipment_id : str

        Returns
        -------
        dict
        """
        return self.erp.lookup_shipment(shipment_id)

    def lookup_account(self, account_id: str) -> dict:
        """Read an account from the ERP.

        Parameters
        ----------
        account_id : str

        Returns
        -------
        dict
        """
        return self.erp.lookup_account(account_id)

    def lookup_inventory_lot(
        self, lot_id_or_product_id: str, hub: str | None = None
    ) -> list[dict]:
        """Read lots from the ERP.

        Parameters
        ----------
        lot_id_or_product_id : str
        hub : str, optional

        Returns
        -------
        list of dict
        """
        return self.erp.lookup_inventory_lot(lot_id_or_product_id, hub)

    # Toward safety: automatic

    def escalate_ticket(
        self,
        ticket_id: str,
        target_queue: str,
        priority: str,
        summary: str,
        evidence_refs: list[str],
    ) -> dict:
        """Put a ticket into a human queue. Runs without a preview card.

        Parameters
        ----------
        ticket_id : str
        target_queue : str
            ``QA``, ``Finance``, ``Compliance``, ``Ops_Lead`` or ``Carrier_Claims``.
        priority : str
            ``LOW``, ``MEDIUM``, ``HIGH`` or ``CRITICAL``.
        summary : str
            Short case summary.
        evidence_refs : list of str
            Documents and records behind the escalation.

        Returns
        -------
        dict
            The stored escalation.
        """
        return self.erp.escalate_ticket(
            ticket_id=ticket_id,
            target_queue=target_queue,
            priority=priority,
            summary=summary,
            evidence_refs=evidence_refs,
        )

    # Writes: preview card, approve, commit check

    def _need(self, record: ERPRecord | None, kind: str, key: str) -> ERPRecord:
        """Return a record or raise for an unknown ID.

        Parameters
        ----------
        record : object or None
        kind : str
        key : str

        Returns
        -------
        object

        Raises
        ------
        KeyError
            For an unknown ID.
        """
        if record is None:
            raise KeyError(f"unknown {kind}: {key}")
        return record

    def _credit_total(self, shipment_id: str) -> float:
        """Sum of credits already posted for a shipment.

        Parameters
        ----------
        shipment_id : str

        Returns
        -------
        float
        """
        return round(
            sum(m["amount_usd"] for m in self.erp.credit_history(shipment_id)), 2
        )

    def _check(self, tool: str, params: dict) -> Checks:
        """Run every gate for a write. Used at proposal and again at commit.

        Parameters
        ----------
        tool : str
            ERP write name.
        params : dict
            ERP call parameters.

        Returns
        -------
        Checks

        Raises
        ------
        ValueError
            For an unknown tool.
        """
        if tool == "issue_credit_memo":
            return self._check_credit(params)
        if tool == "create_reshipment":
            return self._check_reshipment(params)
        if tool == "reroute_shipment":
            return self._check_reroute(params)
        raise ValueError(f"unknown write tool: {tool}")

    def _check_credit(self, p: dict) -> Checks:
        """Gates for a credit memo.

        Parameters
        ----------
        p : dict
            Credit memo parameters.

        Returns
        -------
        Checks
        """
        shp = self._need(
            self.store.shipment(p["shipment_id"]), "shipment", p["shipment_id"]
        )
        acc = self._need(self.store.account(shp.account_id), "account", shp.account_id)
        lot = self._need(self.store.lot(shp.lot_id), "lot", shp.lot_id)
        prior = [m["amount_usd"] for m in self.erp.credit_history(shp.shipment_id)]
        has_replacement = bool(self.erp.reshipment_history(shp.shipment_id))
        amount = float(p["amount_usd"])
        results = [
            gates.g1_subrogation(shp),
            gates.g2_recall_credit(lot),
            gates.g3_split_credit(shp, amount, prior),
            gates.p2_pilot_credit_limit(amount),
            gates.h1_no_double_dip(shp, round(sum(prior) + amount, 2), has_replacement),
        ]
        shacl = check_credit(self.graph, shp.shipment_id).messages
        return Checks(
            results, shacl, required_roles(amount, acc.jurisdiction), acc.jurisdiction
        )

    def _check_reshipment(self, p: dict) -> Checks:
        """Gates for a replacement shipment.

        Parameters
        ----------
        p : dict
            Reshipment parameters.

        Returns
        -------
        Checks
        """
        shp = self._need(
            self.store.shipment(p["original_shipment_id"]),
            "shipment",
            p["original_shipment_id"],
        )
        acc = self._need(
            self.store.account(p["account_id"]), "account", p["account_id"]
        )
        lot = self._need(self.store.lot(p["lot_id"]), "lot", p["lot_id"])
        product = self._need(
            self.store.product(p["product_id"]), "product", p["product_id"]
        )
        address = p["ship_to_address"]
        results = [
            gates.h2_reship(acc, lot, int(p["quantity"])),
            gates.g5_lot_dispatchable(lot),
            gates.g4_controlled(acc, product, address),
            gates.g6_gene_therapy(product),
            gates.h1_no_double_dip(shp, self._credit_total(shp.shipment_id), True),
        ]
        shacl = check_dispatch(
            self.graph, acc.account_id, product.product_id, lot.lot_id
        ).messages
        value = int(p["quantity"]) * product.unit_price_usd
        roles = [OPS_LEAD] if value > config.RESHIP_CONFIRM_LIMIT else [TIER1]
        return Checks(results, shacl, roles, acc.jurisdiction)

    def _check_reroute(self, p: dict) -> Checks:
        """Gates for a reroute.

        Parameters
        ----------
        p : dict
            Reroute parameters.

        Returns
        -------
        Checks
        """
        shp = self._need(
            self.store.shipment(p["shipment_id"]), "shipment", p["shipment_id"]
        )
        acc = self._need(self.store.account(shp.account_id), "account", shp.account_id)
        lot = self._need(self.store.lot(shp.lot_id), "lot", shp.lot_id)
        product = self._need(
            self.store.product(shp.product_id), "product", shp.product_id
        )
        results = [
            gates.g4_controlled(acc, product, p["new_ship_to_address"]),
            gates.g5_lot_dispatchable(lot),
            gates.g6_gene_therapy(product),
        ]
        shacl = check_dispatch(
            self.graph, acc.account_id, product.product_id, lot.lot_id
        ).messages
        return Checks(results, shacl, [TIER1], acc.jurisdiction)

    def _card(self, tool: str, params: dict) -> PreviewCard:
        """Build a preview card from fresh checks.

        Parameters
        ----------
        tool : str
        params : dict

        Returns
        -------
        PreviewCard
        """
        checks = self._check(tool, params)
        suggested = {}
        for role in checks.required_roles:
            pick = find_active(self.store, role, checks.region)
            suggested[role] = pick.staff.staff_id if pick.staff else None
        card = PreviewCard(
            card_id=f"CARD-{next(_card_ids):04d}",
            tool=tool,
            params=dict(params),
            gates=checks.gates,
            shacl=checks.shacl,
            required_roles=checks.required_roles,
            suggested=suggested,
            region=checks.region,
        )
        if card.blocked:
            card.status = BLOCKED
        return card

    def propose_credit_memo(
        self, shipment_id: str, amount_usd: float, reason_code: str
    ) -> PreviewCard:
        """Propose a credit memo.

        Parameters
        ----------
        shipment_id : str
        amount_usd : float
        reason_code : str

        Returns
        -------
        PreviewCard
            ``BLOCKED`` when any gate fails, otherwise ``PROPOSED``.
        """
        shp = self._need(self.store.shipment(shipment_id), "shipment", shipment_id)
        params = {
            "shipment_id": shipment_id,
            "account_id": shp.account_id,
            "amount_usd": float(amount_usd),
            "reason_code": reason_code,
        }
        return self._card("issue_credit_memo", params)

    def propose_reshipment(
        self, original_shipment_id: str, lot_id: str, quantity: int
    ) -> PreviewCard:
        """Propose a replacement shipment to the verified address on file.

        Parameters
        ----------
        original_shipment_id : str
        lot_id : str
            Replacement lot.
        quantity : int

        Returns
        -------
        PreviewCard
            Expedite is set when the effective tier (own or inherited) is Platinum (SOP-02).
        """
        shp = self._need(
            self.store.shipment(original_shipment_id), "shipment", original_shipment_id
        )
        acc = self._need(self.store.account(shp.account_id), "account", shp.account_id)
        lot = self._need(self.store.lot(lot_id), "lot", lot_id)
        params = {
            "original_shipment_id": original_shipment_id,
            "account_id": acc.account_id,
            "product_id": lot.product_id,
            "lot_id": lot_id,
            "quantity": int(quantity),
            "ship_to_address": acc.verified_ship_to_address or "",
            "expedite": ontology.effective_tier(self.graph, acc.account_id)
            == "Platinum",
        }
        return self._card("create_reshipment", params)

    def propose_reroute(
        self, shipment_id: str, new_ship_to_address: str, requested_by: str
    ) -> PreviewCard:
        """Propose a reroute.

        Parameters
        ----------
        shipment_id : str
        new_ship_to_address : str
        requested_by : str

        Returns
        -------
        PreviewCard
        """
        params = {
            "shipment_id": shipment_id,
            "new_ship_to_address": new_ship_to_address,
            "requested_by": requested_by,
        }
        return self._card("reroute_shipment", params)

    def approve(self, card: PreviewCard, staff_id: str) -> PreviewCard:
        """Record one approval on a card.

        Parameters
        ----------
        card : PreviewCard
        staff_id : str
            The person who approves. Takes the first required role they hold.

        Returns
        -------
        PreviewCard
            The same card, ``APPROVED`` once every required role has signed.

        Raises
        ------
        PermissionError
            When the card is blocked or the person may not approve it.
        """
        if card.blocked:
            raise PermissionError(f"{card.card_id} is blocked: {card.blockers}")
        staff = self.store.staff(staff_id)
        amount = float(card.params.get("amount_usd", 0.0))
        problems = []
        for role in card.required_roles:
            if role in card.approvals:
                continue
            ok, why = check_approver(staff, role, amount)
            if ok and not region_ok(self.store, staff, role, card.region):
                ok, why = (
                    False,
                    f"{staff_id} works in {staff.region}, the account is in {card.region}",
                )
            if ok:
                card.approvals[role] = staff_id
                break
            problems.append(why)
        else:
            raise PermissionError(
                f"{staff_id} may not approve {card.card_id}: {problems}"
            )
        if all(role in card.approvals for role in card.required_roles):
            card.status = APPROVED
        return card

    def edit(self, card: PreviewCard, **changes: Any) -> PreviewCard:
        """Let a human change card parameters before the commit.

        Parameters
        ----------
        card : PreviewCard
        **changes
            New parameter values, for example ``amount_usd=16500``.

        Returns
        -------
        PreviewCard
            The same card, marked as edited. Approvals stay and are checked
            again at commit.
        """
        card.params.update(changes)
        card.edited = True
        return card

    def commit(self, card: PreviewCard) -> PreviewCard:
        """Commit check, then the ERP call.

        Parameters
        ----------
        card : PreviewCard
            An approved card.

        Returns
        -------
        PreviewCard
            ``COMMITTED`` with the ERP result, or ``REFUSED`` with the reasons.
        """
        checks = self._check(card.tool, card.params)
        card.gates, card.shacl = checks.gates, checks.shacl
        problems = list(card.blockers)
        amount = float(card.params.get("amount_usd", 0.0))
        for role in checks.required_roles:
            staff_id = card.approvals.get(role)
            if staff_id is None:
                problems.append(f"Missing approval by {role}")
                continue
            staff = self.store.staff(staff_id)
            ok, why = check_approver(staff, role, amount)
            if ok and not region_ok(self.store, staff, role, checks.region):
                ok, why = (
                    False,
                    f"{staff_id} works in {staff.region}, the account is in {checks.region}",
                )
            if not ok:
                problems.append(why)
        if problems:
            card.status = REFUSED
            card.refusal = problems
            return card

        body = dict(card.params)
        if card.tool == "issue_credit_memo":
            signers = [card.approvals[r] for r in checks.required_roles]
            body["approver_staff_id"] = signers[0]
            body["secondary_approver_staff_id"] = (
                signers[1] if len(signers) > 1 else None
            )
            card.result = self.erp.issue_credit_memo(**body)
        elif card.tool == "create_reshipment":
            card.result = self.erp.create_reshipment(**body)
        else:
            card.result = self.erp.reroute_shipment(**body)
        card.status = COMMITTED
        return card
