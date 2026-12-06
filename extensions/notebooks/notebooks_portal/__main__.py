import logging
import os

import uvicorn

from .config import VERSION

UNTRACED = "health$,/auth/callback,/internal/"


def telemetry(service):
    """Export logs and traces over OTLP/HTTP when OTEL_EXPORTER_OTLP_ENDPOINT is set."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or os.environ.get("OTEL_SDK_DISABLED") == "true":
        return
    from opentelemetry import trace
    from opentelemetry._logs import set_logger_provider
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.logging.handler import LoggingHandler
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource.create({"service.name": os.environ.get("OTEL_SERVICE_NAME") or service,
                                "service.version": VERSION})
    provider = LoggerProvider(resource=resource)
    provider.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter()))
    set_logger_provider(provider)
    logging.getLogger().addHandler(LoggingHandler(logger_provider=provider))
    tracer = TracerProvider(resource=resource)
    tracer.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(tracer)
    HTTPXClientInstrumentor().instrument()
    excluded = ",".join(filter(None, (UNTRACED, os.environ.get("OTEL_PYTHON_FASTAPI_EXCLUDED_URLS"))))
    FastAPIInstrumentor().instrument(excluded_urls=excluded, exclude_spans=["receive", "send"])


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    telemetry("iceberg-notebooks")
    uvicorn.run(
        "notebooks_portal.app:create_app",
        factory=True,
        host=os.environ.get("NOTEBOOKS_HOST", os.environ.get("HOST", "0.0.0.0")),
        port=int(os.environ.get("NOTEBOOKS_PORT", os.environ.get("PORT", "3016"))),
        proxy_headers=True,
        access_log=False,
    )


if __name__ == "__main__":
    main()
