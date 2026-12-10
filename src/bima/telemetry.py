"""OpenTelemetry tracing with GenAI semantic-convention attribute names.

Spans:
  invoke_agent {agent}   one per scenario run (its trace id is stored on the RunRecord as evidence)
  chat {model}           one per model call: provider, model, input/output tokens, rupee cost
  execute_tool {tool}    one per tool call: tool name, injected fault, error

The gen_ai.* conventions were still marked "Development" in 2026, so names can change. Pin your
semconv version and check before building dashboards on them.

By default nothing is exported (the OTel API is a no-op until a provider is set).
`setup("console")` prints spans; `setup("otlp")` sends them to a collector/Jaeger/Langfuse
(needs the `otlp` extra and OTEL_EXPORTER_OTLP_ENDPOINT).
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace

_tracer = trace.get_tracer("bima")


def setup(exporter: str = "none", service_name: str = "bima") -> None:
    if exporter == "none":
        return
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SimpleSpanProcessor
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if exporter == "console":
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    elif exporter == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    elif exporter == "memory":
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        mem = InMemorySpanExporter()
        provider.add_span_processor(SimpleSpanProcessor(mem))
        provider.memory_exporter = mem  # type: ignore[attr-defined]  # handy handle for tests
    trace.set_tracer_provider(provider)
    global _tracer
    _tracer = trace.get_tracer("bima")


@contextmanager
def span(name: str, **attrs: Any) -> Iterator[Any]:
    with _tracer.start_as_current_span(name) as s:
        for k, v in attrs.items():
            if v is not None:
                s.set_attribute(k, v)
        yield s


def current_trace_id() -> str:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx and ctx.trace_id else ""
