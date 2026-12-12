"""SHACL check of a proposed action against the knowledge graph.

The gates in ``rules/gates.py`` are the primary check. The SHACL shapes in
``schema/shapes.ttl`` express the same hard rules declaratively on the graph,
as a second, independent layer (defense in depth). A proposed action becomes a
small node in a copy of the graph, pyshacl validates it, and every violation
comes back as a message with its gate ID.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pyshacl import validate
from rdflib import RDF, Graph, URIRef

from northstar.knowledge.ontology import KG, NS, PREFIXES, node

SHAPES_FILE = Path(__file__).parent / "schema" / "shapes.ttl"
_SHAPES = Graph().parse(SHAPES_FILE, format="turtle")


@dataclass(frozen=True)
class ShaclReport:
    """Result of a SHACL check.

    Attributes
    ----------
    conforms : bool
        True when no shape is violated.
    messages : list of str
        One message per violation, each starting with the gate ID.
    """

    conforms: bool
    messages: list[str]


def _is_controlled(g: Graph, product: URIRef) -> bool:
    """Whether a product is a ControlledProduct, following subclass links.

    Parameters
    ----------
    g : rdflib.Graph
        Knowledge graph with the schema.
    product : URIRef
        Product node.

    Returns
    -------
    bool
    """
    query = PREFIXES + "ASK { ?p a ?c . ?c rdfs:subClassOf* ns:ControlledProduct }"
    return bool(g.query(query, initBindings={"p": product}).askAnswer)


def _run(g: Graph, action: URIRef) -> ShaclReport:
    """Validate the graph and keep the violations of one action.

    Parameters
    ----------
    g : rdflib.Graph
        Copy of the knowledge graph with the action added.
    action : URIRef
        Node of the proposed action.

    Returns
    -------
    ShaclReport
    """
    _, report_graph, _ = validate(
        g, shacl_graph=_SHAPES, inference="none", allow_warnings=True
    )
    sh = "http://www.w3.org/ns/shacl#"
    messages = []
    for result in report_graph.subjects(RDF.type, URIRef(sh + "ValidationResult")):
        if report_graph.value(result, URIRef(sh + "focusNode")) != action:
            continue
        message = report_graph.value(result, URIRef(sh + "resultMessage"))
        messages.append(str(message))
    messages = sorted(set(messages))
    return ShaclReport(conforms=not messages, messages=messages)


def check_dispatch(
    graph: Graph, account_id: str, product_id: str, lot_id: str
) -> ShaclReport:
    """Check a dispatch, reshipment or reroute before the tool runs.

    Parameters
    ----------
    graph : rdflib.Graph
        Knowledge graph from ``ontology.build_graph``. It is not changed.
    account_id : str
        Receiving account.
    product_id : str
        Product to ship.
    lot_id : str
        Lot to ship from.

    Returns
    -------
    ShaclReport
        Violations of the licence, suspension, lot and gene therapy shapes.

    Examples
    --------
    >>> from northstar.data.store import open_store
    >>> from northstar.knowledge.ontology import build_graph
    >>> g = build_graph(open_store())
    >>> check_dispatch(g, "ACC-009", "PRD-302", "LOT-NB-6001").conforms
    False
    """
    g = Graph()
    for triple in graph:
        g.add(triple)
    action = KG["action/dispatch"]
    product = node("product", product_id)
    g.add((action, RDF.type, NS.DispatchAction))
    g.add((action, NS.toAccount, node("account", account_id)))
    g.add((action, NS.ofProduct, product))
    g.add((action, NS.fromLot, node("lot", lot_id)))
    if _is_controlled(graph, product):
        g.add((action, RDF.type, NS.ControlledDispatch))
    return _run(g, action)


def check_credit(graph: Graph, shipment_id: str) -> ShaclReport:
    """Check a credit memo before the tool runs.

    Parameters
    ----------
    graph : rdflib.Graph
        Knowledge graph. It is not changed.
    shipment_id : str
        Shipment the credit is for.

    Returns
    -------
    ShaclReport
        Violations of the subrogation shape.
    """
    g = Graph()
    for triple in graph:
        g.add(triple)
    action = KG["action/credit"]
    g.add((action, RDF.type, NS.CreditAction))
    g.add((action, NS.onShipment, node("shipment", shipment_id)))
    return _run(g, action)
