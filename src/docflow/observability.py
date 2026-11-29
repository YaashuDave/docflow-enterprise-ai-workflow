"""OpenTelemetry tracing (DOCFLOW_OTEL=true).

One trace per request: FastAPI server span -> `docflow.workflow` -> one span per pipeline stage
(security_screen, extract, investigate, control_guard, rules, recommend) -> Semantic Kernel's own
`gen_ai` spans for each model call and tool invocation. Span attributes carry metadata only
(doc type, action, route, token counts, guard/backfill counts) - never document text or field
values, which may contain PII.

Exporter is chosen by standard environment variables, so the code does not change between
environments:
* APPLICATIONINSIGHTS_CONNECTION_STRING -> Azure Monitor / Application Insights
  (needs `uv sync --extra azure-monitor`);
* OTEL_EXPORTER_OTLP_ENDPOINT -> any OTLP backend (the .NET Aspire dashboard in docker-compose,
  Jaeger, Grafana Tempo, ...).
"""

from __future__ import annotations

import logging
import os
from typing import Any

log = logging.getLogger("docflow.observability")
_configured = False


def setup_tracing(service_name: str = "docflow-api") -> str:
    """Configure the global tracer provider once; returns the exporter in use."""
    global _configured
    if _configured:
        return "already-configured"
    # Semantic Kernel emits gen_ai spans (model, tokens, function calls) when this is set. The *_SENSITIVE
    # variant would add prompts/completions to spans; deliberately not enabled.
    os.environ.setdefault("SEMANTICKERNEL_EXPERIMENTAL_GENAI_ENABLE_OTEL_DIAGNOSTICS", "true")
    if os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING"):
        from azure.monitor.opentelemetry import configure_azure_monitor

        configure_azure_monitor(resource=_resource(service_name))
        exporter = "azure-monitor"
    else:
        from opentelemetry import trace
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = TracerProvider(resource=_resource(service_name))
        if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
            exporter = "otlp"
        else:
            log.warning("DOCFLOW_OTEL is on but no exporter is configured; spans are created but not exported")
            exporter = "none"
        trace.set_tracer_provider(provider)
    _configured = True
    return exporter


def _resource(service_name: str) -> Any:
    from opentelemetry.sdk.resources import Resource

    return Resource.create({"service.name": os.environ.get("OTEL_SERVICE_NAME", service_name)})


def instrument_app(app: Any) -> None:
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    setup_tracing()
    FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz")
