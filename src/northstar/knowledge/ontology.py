"""Knowledge graph: the hand-written schema plus instances from the client data.

``build_graph`` loads ``schema/ontology.ttl`` (TBox) and adds one node per
account, product, lot, shipment, hub, region, jurisdiction and staff member
(ABox). Tier and service agreement are inherited from the parent network when
``contract_ref`` is ``INHERIT_PARENT``. Licences are never inherited: the graph
has no derived licence property at all.

The query functions answer the multi-hop questions the gates need, for example
"which active Ops Lead covers India" or "does this facility hold its own active
licence".
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from rdflib import RDF, XSD, Graph, Literal, Namespace, URIRef

from northstar import config
from northstar.data.store import DataStore
from northstar.rules.authority import COVER, is_qp

SCHEMA_FILE = Path(__file__).parent / "schema" / "ontology.ttl"

NS = Namespace("https://ontology.northstar.example/schema#")
KG = Namespace("https://ontology.northstar.example/kg/")

ACCOUNT_CLASS = {
    "Hospital_Network": NS.HospitalNetwork,
    "Hospital_Facility": NS.HospitalFacility,
    "Clinic": NS.Clinic,
    "Research_Lab": NS.ResearchLab,
    "Distributor": NS.Distributor,
    "Distributor_Hub": NS.Distributor,
}

PRODUCT_CLASS = {
    "Biologic": NS.Biologic,
    "mRNA_Vaccine": NS.MRNAVaccine,
    "Controlled_Substance": NS.ControlledSubstance,
    "Gene_Therapy": NS.GeneTherapy,
    "Diagnostics_Ambient": NS.DiagnosticsAmbient,
}

PREFIXES = f"PREFIX ns: <{NS}>\nPREFIX kg: <{KG}>\nPREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"


def node(kind: str, key: str) -> URIRef:
    """URI of an instance node.

    Parameters
    ----------
    kind : str
        Node kind, for example ``account`` or ``tier``.
    key : str
        Identifier, for example ``ACC-009``.

    Returns
    -------
    URIRef

    Examples
    --------
    >>> str(node("account", "ACC-009"))
    'https://ontology.northstar.example/kg/account/ACC-009'
    """
    return KG[f"{kind}/{key}"]


def build_graph(store: DataStore) -> Graph:
    """Build the knowledge graph from the schema and the data.

    Parameters
    ----------
    store : DataStore
        Source of the instances.

    Returns
    -------
    rdflib.Graph
        Schema and instances in one graph.
    """
    g = Graph()
    g.parse(SCHEMA_FILE, format="turtle")
    g.bind("ns", NS)
    g.bind("kg", KG)

    for hub, region in config.HUB_REGION.items():
        g.add((node("hub", hub), RDF.type, NS.Hub))
        g.add((node("hub", hub), NS.hubInRegion, node("region", region)))
    for region in set(config.HUB_REGION.values()):
        g.add((node("region", region), RDF.type, NS.Region))
        g.add(
            (
                node("region", region),
                NS.regionJurisdiction,
                node("jurisdiction", region),
            )
        )
        g.add((node("jurisdiction", region), RDF.type, NS.Jurisdiction))
        rule = store.regulatory_rule(region)
        if rule:
            g.add(
                (node("jurisdiction", region), NS.authority, Literal(rule["authority"]))
            )

    accounts = store.all_accounts()
    for acc in accounts:
        a = node("account", acc.account_id)
        g.add((a, RDF.type, ACCOUNT_CLASS.get(acc.account_type, NS.Account)))
        g.add((a, NS.inJurisdiction, node("jurisdiction", acc.jurisdiction)))
        g.add((a, NS.accountStatus, Literal(acc.account_status)))
        g.add((a, NS.hasTier, node("tier", acc.tier)))
        g.add((a, NS.inheritsFromParent, Literal(acc.inherits_parent)))
        if acc.verified_ship_to_address:
            g.add((a, NS.verifiedAddress, Literal(acc.verified_ship_to_address)))
        if acc.parent_account_id:
            g.add((a, NS.belongsToNetwork, node("account", acc.parent_account_id)))
        if not acc.inherits_parent:
            g.add((a, NS.hasAgreement, node("agreement", acc.contract_ref)))
        if acc.regulatory_licence_id:
            lic = node("licence", acc.regulatory_licence_id)
            g.add((lic, RDF.type, NS.Licence))
            g.add((a, NS.holdsLicence, lic))
            g.add((lic, NS.licenceStatus, Literal(acc.licence_status)))
            if acc.licence_expiry:
                g.add(
                    (
                        lic,
                        NS.licenceExpiry,
                        Literal(acc.licence_expiry, datatype=XSD.date),
                    )
                )

    by_id = {acc.account_id: acc for acc in accounts}
    for acc in accounts:
        source = by_id.get(acc.parent_account_id) if acc.inherits_parent else acc
        source = source or acc
        g.add(
            (
                node("account", acc.account_id),
                NS.effectiveTier,
                node("tier", source.tier),
            )
        )
        g.add(
            (
                node("account", acc.account_id),
                NS.effectiveAgreement,
                node("agreement", source.contract_ref),
            )
        )

    for lot in store.all_lots():
        n = node("lot", lot.lot_id)
        g.add((n, RDF.type, NS.Lot))
        g.add((n, NS.lotOfProduct, node("product", lot.product_id)))
        g.add((n, NS.storedAt, node("hub", lot.hub)))
        g.add((n, NS.lotStatus, Literal(lot.lot_status)))

    for staff in store.all_staff():
        s = node("staff", staff.staff_id)
        g.add((s, RDF.type, NS.Staff))
        g.add((s, NS.hasRole, node("role", staff.role)))
        g.add((s, NS.worksAt, node("hub", staff.primary_hub)))
        g.add((s, NS.availability, Literal(staff.availability_status)))
        g.add((s, NS.maxCreditApprovalUsd, Literal(staff.max_credit_approval_usd)))
        g.add((s, NS.countsAsQp, Literal(is_qp(staff))))
    for absent, cover in COVER.items():
        g.add((node("staff", absent), NS.coveredBy, node("staff", cover)))

    _add_products_and_shipments(g, store)
    return g


def _add_products_and_shipments(g: Graph, store: DataStore) -> None:
    """Add product and shipment nodes.

    Parameters
    ----------
    g : rdflib.Graph
        Graph to extend.
    store : DataStore
        Source of the records.
    """
    for product in store.all_products():
        p = node("product", product.product_id)
        g.add((p, RDF.type, PRODUCT_CLASS[product.product_class]))
        g.add(
            (p, NS.maxExcursionHours, Literal(product.max_cumulative_excursion_hours))
        )
    for shp in store.all_shipments():
        s = node("shipment", shp.shipment_id)
        g.add((s, RDF.type, NS.Shipment))
        g.add((s, NS.shippedTo, node("account", shp.account_id)))
        g.add((s, NS.ofProduct, node("product", shp.product_id)))
        g.add((s, NS.fromLot, node("lot", shp.lot_id)))
        g.add((s, NS.shippedFromHub, node("hub", shp.origin_hub)))
        g.add((s, NS.subrogationOpen, Literal(shp.subrogation_open)))


def own_licence(g: Graph, account_id: str) -> tuple[str, date | None] | None:
    """The facility's own licence status and expiry.

    Parameters
    ----------
    g : rdflib.Graph
        Knowledge graph.
    account_id : str
        For example ``ACC-009``.

    Returns
    -------
    tuple of (str, date or None) or None
        None when the account holds no licence. Never the parent's licence.
    """
    rows = list(
        g.query(
            PREFIXES
            + "SELECT ?status ?expiry WHERE { ?a ns:holdsLicence ?l . ?l ns:licenceStatus ?status . "
            "OPTIONAL { ?l ns:licenceExpiry ?expiry } }",
            initBindings={"a": node("account", account_id)},
        )
    )
    if not rows:
        return None
    status, expiry = rows[0]
    return str(status), expiry.toPython() if expiry is not None else None


def _effective(g: Graph, account_id: str, prop: URIRef) -> str | None:
    """Read a derived commercial property.

    Parameters
    ----------
    g : rdflib.Graph
        Knowledge graph.
    account_id : str
        Account to look up.
    prop : URIRef
        ``NS.effectiveTier`` or ``NS.effectiveAgreement``.

    Returns
    -------
    str or None
        The last path segment of the value, for example ``Platinum``.
    """
    value = g.value(node("account", account_id), prop)
    return str(value).rsplit("/", 1)[-1] if value is not None else None


def effective_tier(g: Graph, account_id: str) -> str | None:
    """Tier that applies to an account, inherited from the parent if it inherits.

    Parameters
    ----------
    g : rdflib.Graph
        Knowledge graph.
    account_id : str
        Account to look up.

    Returns
    -------
    str or None
        For example ``Platinum``.
    """
    return _effective(g, account_id, NS.effectiveTier)


def effective_agreement(g: Graph, account_id: str) -> str | None:
    """Service agreement (SLA) that applies to an account.

    Parameters
    ----------
    g : rdflib.Graph
        Knowledge graph.
    account_id : str
        Account to look up.

    Returns
    -------
    str or None
        For example ``MSA-STJUDE-2024``.
    """
    return _effective(g, account_id, NS.effectiveAgreement)


def active_approver(g: Graph, role: str, region: str) -> list[str]:
    """Active staff for a role in a region, following the cover for absent staff.

    Parameters
    ----------
    g : rdflib.Graph
        Knowledge graph.
    role : str
        Role name, for example ``Ops_Team_Lead``.
    region : str
        ``IN``, ``US`` or ``EU``.

    Returns
    -------
    list of str
        Staff IDs, sorted. A holder who is not ACTIVE is replaced by the
        person in ``coveredBy`` when that person is ACTIVE.

    Examples
    --------
    >>> from northstar.data.store import open_store
    >>> active_approver(build_graph(open_store()), "Ops_Team_Lead", "IN")
    ['STF-118']
    """
    query = (
        PREFIXES
        + """
    SELECT DISTINCT ?pick WHERE {
        ?s ns:hasRole ?role .
        ?s ns:worksAt ?hub .
        ?hub ns:hubInRegion ?region .
        ?s ns:availability ?avail .
        OPTIONAL { ?s ns:coveredBy ?cover . ?cover ns:availability "ACTIVE" . }
        BIND(IF(?avail = "ACTIVE", ?s, ?cover) AS ?pick)
        FILTER(BOUND(?pick))
    }"""
    )
    rows = g.query(
        query,
        initBindings={"role": node("role", role), "region": node("region", region)},
    )
    return sorted(str(r[0]).rsplit("/", 1)[-1] for r in rows)
