"""Shared fixtures: the real client data, loaded once per test session."""

from __future__ import annotations

import pytest

from northstar.data.store import FileStore, open_store
from northstar.knowledge.ontology import build_graph
from northstar.knowledge.registry import Registry


@pytest.fixture(scope="session")
def store() -> FileStore:
    """The client data as a ``FileStore``.

    Returns
    -------
    FileStore
    """
    return open_store()


@pytest.fixture(scope="session")
def registry() -> Registry:
    """The policy document registry.

    Returns
    -------
    Registry
    """
    return Registry()


@pytest.fixture(scope="session")
def graph(store):
    """The knowledge graph built from the client data.

    Parameters
    ----------
    store : FileStore
        Session store fixture.

    Returns
    -------
    rdflib.Graph
    """
    return build_graph(store)


@pytest.fixture()
def erp_http(store):
    """A fresh mock ERP with an in-memory database, as an HTTP test client.

    Parameters
    ----------
    store : FileStore
        Session store fixture.

    Returns
    -------
    fastapi.testclient.TestClient
    """
    from fastapi.testclient import TestClient

    from mock_erp.app import create_app

    return TestClient(create_app(store, ":memory:"))


@pytest.fixture()
def toolbox(store, graph, erp_http):
    """The pilot's tools wired to a fresh mock ERP.

    Parameters
    ----------
    store : FileStore
        Session store fixture.
    graph : rdflib.Graph
        Session graph fixture.
    erp_http : TestClient
        Fresh mock ERP.

    Returns
    -------
    ToolBox
    """
    from northstar.actions.erp_client import ERPClient
    from northstar.actions.tools import ToolBox

    return ToolBox(store, graph, ERPClient(http=erp_http))


@pytest.fixture(scope="session")
def tickets():
    """All tickets by number, for example ``tickets["1016"]``, and the display names.

    Returns
    -------
    tuple[dict[str, Ticket], dict[str, str]]
    """
    from northstar.ai.intake import load_tickets

    loaded, names = load_tickets()
    return {t.ticket_id[-4:]: t for t in loaded}, names


@pytest.fixture()
def spans(tmp_path):
    """Tracing into memory and into a temporary JSON folder.

    Returns
    -------
    InMemorySpanExporter
        Its folder for JSON traces is ``tmp_path / "traces"``.
    """
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from northstar import tracing

    exporter = InMemorySpanExporter()
    tracing.setup_tracing(extra=[exporter], json_folder=tmp_path / "traces")
    return exporter


def make_pipeline(store, registry, graph, toolbox, tickets, llm=None):
    """Build a pipeline on the test fixtures.

    Parameters
    ----------
    store : FileStore
        Fixture, the same for the three below.
    registry : Registry
    graph : rdflib.Graph
    toolbox : ToolBox
    tickets : tuple[dict[str, Ticket], dict[str, str]]
        The ``tickets`` fixture.
    llm : LLM | None, optional

    Returns
    -------
    Pipeline
    """
    from northstar.actions.workflow import Pipeline

    return Pipeline(store, registry, graph, toolbox, llm, tickets[1])


@pytest.fixture()
def pipeline(store, registry, graph, toolbox, tickets, spans):
    """Pipeline with the keyword router, a fresh mock ERP and tracing into memory.

    Returns
    -------
    Pipeline
    """
    return make_pipeline(store, registry, graph, toolbox, tickets)


@pytest.fixture()
def pipeline_with(store, registry, graph, toolbox, tickets, spans):
    """Factory for a pipeline with a given model, for example a ``FakeLLM``.

    Returns
    -------
    Callable[[LLM | None], Pipeline]
        ``pipeline_with(llm)`` returns a Pipeline.
    """
    return lambda llm: make_pipeline(store, registry, graph, toolbox, tickets, llm)
