"""Tracing with OpenTelemetry: one instrumentation, several exporters.

Every ticket is one trace. The root span is named ``ticket`` and carries
``ticket.id``. Child spans cover the steps: intake, routing (model call),
records, terms, each gate, each tool and the decision.

Exporters:

- ``JsonTraceExporter``: always on. Writes one JSON file per ticket to
  ``runtime/traces/<ticket id>.json`` for the eval and the Streamlit view.
- LangSmith over OTLP: on when ``LANGSMITH_TRACING=true`` and a key is set.
- Tests add an ``InMemorySpanExporter`` and check the spans directly.

Model call spans follow the OpenTelemetry GenAI names
(``gen_ai.request.model``, ``gen_ai.usage.input_tokens`` and so on).
"""

from __future__ import annotations

import json
import threading
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)

from northstar import config

# Value types an OpenTelemetry span attribute accepts
type Scalar = str | bool | int | float
type AttrValue = Scalar | list[Scalar]

_provider: TracerProvider | None = None


def _iso(ns: int | None) -> str | None:
    """Convert OpenTelemetry nanoseconds to an ISO timestamp.

    Parameters
    ----------
    ns : int or None

    Returns
    -------
    str or None
    """
    if ns is None:
        return None
    return datetime.fromtimestamp(ns / 1e9, tz=timezone.utc).isoformat()


def span_to_dict(span: ReadableSpan) -> dict:
    """Turn a finished span into plain JSON data.

    Parameters
    ----------
    span : ReadableSpan

    Returns
    -------
    dict
        Name, IDs, start, end, duration in ms, attributes, events and status.
    """
    attrs = {}
    for key, value in (span.attributes or {}).items():
        attrs[key] = list(value) if isinstance(value, tuple) else value
    duration = None
    if span.start_time and span.end_time:
        duration = round((span.end_time - span.start_time) / 1e6, 2)
    return {
        "name": span.name,
        "span_id": format(span.context.span_id, "016x"),
        "parent_id": format(span.parent.span_id, "016x") if span.parent else None,
        "start": _iso(span.start_time),
        "end": _iso(span.end_time),
        "duration_ms": duration,
        "attributes": attrs,
        "events": [
            {"name": e.name, "attributes": dict(e.attributes or {})}
            for e in span.events
        ],
        "status": span.status.status_code.name,
    }


class JsonTraceExporter(SpanExporter):
    """Collect the spans of each trace and write one JSON file per ticket.

    The root span ends last. When it arrives, the file is written and the
    buffer for that trace is cleared.

    Parameters
    ----------
    folder : Path
        Target folder, created if missing.
    """

    def __init__(self, folder: Path = config.TRACE_DIR) -> None:
        self.folder = Path(folder)
        self._buffer: dict[int, list[ReadableSpan]] = defaultdict(list)
        self._lock = threading.Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Buffer spans and write the file when a root span ends.

        Parameters
        ----------
        spans : sequence of ReadableSpan

        Returns
        -------
        SpanExportResult
        """
        with self._lock:
            for span in spans:
                trace_id = span.context.trace_id
                self._buffer[trace_id].append(span)
                if span.parent is None:
                    self._write(span, self._buffer.pop(trace_id))
        return SpanExportResult.SUCCESS

    def _write(self, root: ReadableSpan, spans: list[ReadableSpan]) -> None:
        """Write one trace file.

        Parameters
        ----------
        root : ReadableSpan
        spans : list of ReadableSpan
        """
        ticket_id = (root.attributes or {}).get(
            "ticket.id", format(root.context.trace_id, "032x")
        )
        self.folder.mkdir(parents=True, exist_ok=True)
        ordered = sorted(spans, key=lambda s: s.start_time or 0)
        data = {
            "ticket_id": ticket_id,
            "trace_id": format(root.context.trace_id, "032x"),
            "spans": [span_to_dict(s) for s in ordered],
        }
        path = self.folder / f"{ticket_id}.json"
        path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")

    def shutdown(self) -> None:
        """Nothing to release."""


def _langsmith_exporter() -> SpanExporter | None:
    """Build the OTLP exporter for LangSmith when it is switched on.

    Returns
    -------
    SpanExporter or None
        None when ``LANGSMITH_TRACING`` is off or no key is set.
    """
    key = config.env("LANGSMITH_API_KEY")
    if not (config.LANGSMITH_TRACING and key):
        return None
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    return OTLPSpanExporter(
        endpoint=f"{config.LANGSMITH_ENDPOINT.rstrip('/')}/otel/v1/traces",
        headers={"x-api-key": key, "Langsmith-Project": config.LANGSMITH_PROJECT},
    )


def setup_tracing(
    extra: Sequence[SpanExporter] = (), json_folder: Path | None = config.TRACE_DIR
) -> TracerProvider:
    """Create the tracer provider used by the pipeline.

    Parameters
    ----------
    extra : sequence of SpanExporter
        Further exporters, for example an ``InMemorySpanExporter`` in tests.
    json_folder : Path or None
        Folder for the JSON traces. None switches the JSON file off.

    Returns
    -------
    TracerProvider
        The provider, also kept as the module default.
    """
    global _provider
    provider = TracerProvider()
    if json_folder is not None:
        provider.add_span_processor(SimpleSpanProcessor(JsonTraceExporter(json_folder)))
    for exporter in extra:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    langsmith = _langsmith_exporter()
    if langsmith is not None:
        provider.add_span_processor(BatchSpanProcessor(langsmith))
    _provider = provider
    return provider


def tracer() -> trace.Tracer:
    """Return the pipeline tracer, setting up the default provider once.

    Returns
    -------
    opentelemetry.trace.Tracer
    """
    if _provider is None:
        setup_tracing()
    return _provider.get_tracer("northstar")


def flush() -> None:
    """Send buffered spans, for example to LangSmith before the program ends."""
    if _provider is not None:
        _provider.force_flush()


def _attr(value: object) -> AttrValue:
    """Make a value fit for a span attribute.

    Parameters
    ----------
    value : object

    Returns
    -------
    str, bool, int, float or list
        Lists of plain values stay lists, everything else becomes JSON text.
    """
    if isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, (list, tuple)) and all(
        isinstance(v, (str, bool, int, float)) for v in value
    ):
        return list(value)
    return json.dumps(value, default=str)


def set_attrs(span: trace.Span, attrs: dict[str, Any]) -> None:
    """Set several attributes, skipping None values.

    Parameters
    ----------
    span : opentelemetry.trace.Span
    attrs : dict
        Attribute name to value, for example ``{"gate.passed": False}``.
    """
    for key, value in attrs.items():
        if value is not None:
            span.set_attribute(key, _attr(value))


@contextmanager
def span(name: str, attrs: dict[str, Any] | None = None) -> Iterator[trace.Span]:
    """Open a child span with attributes.

    Parameters
    ----------
    name : str
        Span name, for example ``gate`` or ``route``.
    attrs : dict, optional
        Attributes, see ``set_attrs``.

    Yields
    ------
    opentelemetry.trace.Span
    """
    with tracer().start_as_current_span(name) as current:
        set_attrs(current, attrs or {})
        yield current
