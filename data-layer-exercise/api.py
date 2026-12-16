from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Response
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Histogram,
    generate_latest,
)
from data_access import create_repository


def configure_tracing() -> TracerProvider:
    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": os.getenv("OTEL_SERVICE_NAME", "data-product-api")}
        )
    )
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    if endpoint:
        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint))
        )
    trace.set_tracer_provider(provider)
    return provider


TRACING_PROVIDER = configure_tracing()
TRACER = trace.get_tracer("data-product-api")
PRODUCT_LOOKUPS = Counter(
    "product_lookups",
    "Product lookups by cache result and outcome",
    ("cache_hit", "status"),
)
PRODUCT_LOOKUP_DURATION = Histogram(
    "product_lookup_duration_seconds",
    "End-to-end product API lookup latency",
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5),
)
SIMULATED_DELAY = Histogram(
    "product_simulated_delay_seconds",
    "Configured synthetic product lookup delay",
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5),
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    TRACING_PROVIDER.force_flush()


app = FastAPI(
    title="Data Product API",
    description="PostgreSQL and Redis product API with traceable simulated latency.",
    lifespan=lifespan,
)
FastAPIInstrumentor.instrument_app(app)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/products/{sku}")
async def get_product(sku: str, delay_ms: int = 0) -> dict[str, object]:
    delay_ms = max(0, min(delay_ms, 5000))
    started_at = time.perf_counter()
    cache_hit = False
    cache_hit_label = "unknown"
    status = "success"
    with TRACER.start_as_current_span("product.lookup") as span:
        span.set_attribute("product.sku", sku)
        span.set_attribute("product.requested_delay_ms", delay_ms)

        repository = create_repository()
        try:
            product = repository.get_by_sku(sku)
            cache_hit = repository.last_cache_hit
            cache_hit_label = "true" if cache_hit else "false"
        finally:
            repository.cache.close()

        if product is None:
            span.set_attribute("product.found", False)
            PRODUCT_LOOKUPS.labels(cache_hit=cache_hit_label, status="not_found").inc()
            PRODUCT_LOOKUP_DURATION.observe(time.perf_counter() - started_at)
            raise HTTPException(status_code=404, detail="Product not found")

        span.set_attribute("product.cache_hit", cache_hit)
        span.set_attribute("product.found", True)

        if delay_ms:
            with TRACER.start_as_current_span("simulation.delay") as delay_span:
                delay_span.set_attribute("delay.requested_ms", delay_ms)
                await asyncio.sleep(delay_ms / 1000)
                SIMULATED_DELAY.observe(delay_ms / 1000)

        span.set_attribute(
            "product.lookup.latency_ms",
            round((time.perf_counter() - started_at) * 1000, 3),
        )
        PRODUCT_LOOKUPS.labels(cache_hit=cache_hit_label, status=status).inc()
        PRODUCT_LOOKUP_DURATION.observe(time.perf_counter() - started_at)
        return {
            **product,
            "cache_hit": cache_hit,
            "simulated_delay_ms": delay_ms,
        }
