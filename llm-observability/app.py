from __future__ import annotations

import os
import time
from contextlib import asynccontextmanager
from uuid import uuid4

from anthropic import AsyncAnthropic
from anthropic.types import TextBlock
from fastapi import FastAPI, HTTPException, Response, status
import httpx
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span, Status, StatusCode
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, ConfigDict, Field


LLM_PROVIDER = os.getenv("LLM_PROVIDER", "mock").strip().lower()
MODEL_NAME = os.getenv("LLM_MODEL", "mock-grounded-llm")
INPUT_COST_PER_MILLION = float(os.getenv("INPUT_COST_PER_MILLION", "0.15"))
OUTPUT_COST_PER_MILLION = float(os.getenv("OUTPUT_COST_PER_MILLION", "0.60"))

RAG_REQUESTS = Counter(
    "rag_requests",
    "RAG pipeline requests by outcome",
    ("status",),
)
LLM_INPUT_TOKENS = Counter(
    "llm_input_tokens",
    "Estimated or provider-reported input tokens",
    ("model",),
)
LLM_OUTPUT_TOKENS = Counter(
    "llm_output_tokens",
    "Estimated or provider-reported output tokens",
    ("model",),
)
LLM_COST_USD = Counter(
    "llm_cost_usd",
    "Estimated LLM cost in USD",
    ("model",),
)
LLM_DURATION = Histogram(
    "llm_call_duration_seconds",
    "LLM call latency in seconds",
    ("model",),
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
RETRIEVAL_DURATION = Histogram(
    "rag_retrieval_duration_seconds",
    "RAG retrieval latency in seconds",
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5),
)
ANSWER_QUALITY = Histogram(
    "rag_answer_quality_score",
    "User-submitted answer quality score from 1 to 5",
    buckets=(1, 2, 3, 4, 5),
)

DOCUMENTS = (
    {
        "id": "guide-1",
        "text": (
            "The observability service retrieves relevant passages before "
            "generating an answer. Retrieval latency is measured separately "
            "from LLM generation latency."
        ),
    },
    {
        "id": "guide-2",
        "text": (
            "LLM input and output token usage is recorded per model. Estimated "
            "cost is calculated from token counts and the configured per-million "
            "token prices."
        ),
    },
    {
        "id": "guide-3",
        "text": (
            "Users can rate answers from one to five. Prometheus alerts on "
            "sustained cost increases and elevated RAG request error rates."
        ),
    },
)


def _configure_tracing() -> TracerProvider:
    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": os.getenv(
                    "OTEL_SERVICE_NAME", "llm-observability"
                )
            }
        )
    )
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    if endpoint:
        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint))
        )
    trace.set_tracer_provider(provider)
    return provider


TRACER_PROVIDER = _configure_tracing()
TRACER = trace.get_tracer("llm-observability.rag")


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    TRACER_PROVIDER.force_flush()


app = FastAPI(
    title="LLM Observability Demo",
    description="A locally runnable traced RAG pipeline with usage metrics.",
    lifespan=lifespan,
)
FastAPIInstrumentor.instrument_app(app)
HTTPXClientInstrumentor().instrument()


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=3, max_length=2000)
    simulate_error: bool = False
    simulate_cost_spike: bool = False
    sku: str | None = Field(default=None, min_length=3, max_length=64)
    simulate_delay_ms: int = Field(default=0, ge=0, le=5000)


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer_id: str = Field(min_length=1, max_length=64)
    score: int = Field(ge=1, le=5)


def _estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


async def _retrieve(question: str, span: Span, sku: str | None, delay_ms: int) -> list[dict[str, str]]:
    started_at = time.perf_counter()
    api_url = os.getenv("DATA_PRODUCT_API_URL", "").strip()
    documents: list[dict[str, str]]
    if api_url and sku:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(
                    f"{api_url.rstrip('/')}/products/{sku}",
                    params={"delay_ms": delay_ms},
                )
            if response.status_code == 404:
                raise RuntimeError(f"Product not found: {sku}")
            response.raise_for_status()
            payload = response.json()
            documents = [
                {
                    "id": payload["sku"],
                    "text": (
                        f"{payload['name']} is in the {payload['category']} category "
                        f"at price {payload['price']} with stock {payload['stock']}."
                    ),
                }
            ]
            span.set_attribute("rag.retrieval.source", "data-product-api")
            span.set_attribute("rag.retrieval.cache_hit", bool(payload.get("cache_hit")))
            span.set_attribute("rag.retrieval.api_delay_ms", delay_ms)
        except (httpx.HTTPError, KeyError, RuntimeError) as error:
            span.record_exception(error)
            span.set_attribute("rag.retrieval.source", "static-fallback")
            terms = set(question.lower().split())
            documents = sorted(
                DOCUMENTS,
                key=lambda document: sum(
                    term in document["text"].lower() for term in terms
                ),
                reverse=True,
            )[:2]
    else:
        span.set_attribute("rag.retrieval.source", "static")
        terms = set(question.lower().split())
        documents = sorted(
            DOCUMENTS,
            key=lambda document: sum(
                term in document["text"].lower() for term in terms
            ),
            reverse=True,
        )[:2]
    duration = time.perf_counter() - started_at
    RETRIEVAL_DURATION.observe(duration)
    span.set_attribute("rag.retrieval.document_count", len(documents))
    span.set_attribute(
        "rag.retrieval.document_ids",
        ",".join(document["id"] for document in documents),
    )
    span.set_attribute("rag.retrieval.latency_ms", round(duration * 1000, 3))
    return documents


def _provider_cost(input_tokens: int, output_tokens: int) -> float:
    return (
        input_tokens * INPUT_COST_PER_MILLION
        + output_tokens * OUTPUT_COST_PER_MILLION
    ) / 1_000_000


async def _call_anthropic(question: str, context: str) -> tuple[str, int, int]:
    client = AsyncAnthropic(
        api_key=os.getenv("ANTHROPIC_API_KEY"),
        timeout=float(os.getenv("ANTHROPIC_TIMEOUT_SECONDS", "30")),
    )
    response = await client.messages.create(
        model=MODEL_NAME,
        max_tokens=int(os.getenv("ANTHROPIC_MAX_TOKENS", "1024")),
        system="Answer the question using only the supplied context.",
        messages=[
            {
                "role": "user",
                "content": f"Context:\n{context}\n\nQuestion:\n{question}",
            }
        ],
    )
    text = "".join(
        block.text
        for block in response.content
        if isinstance(block, TextBlock)
    )
    if not text.strip():
        raise RuntimeError("Anthropic response did not contain text.")

    input_tokens = max(0, int(getattr(response.usage, "input_tokens", 0)))
    output_tokens = max(0, int(getattr(response.usage, "output_tokens", 0)))
    return text, input_tokens, output_tokens


async def _call_llm(
    question: str,
    context: str,
    span: Span,
    *,
    simulate_error: bool,
    simulate_cost_spike: bool,
) -> tuple[str, int, int, float]:
    started_at = time.perf_counter()
    try:
        if simulate_error:
            raise RuntimeError("Simulated upstream LLM failure.")

        if LLM_PROVIDER == "anthropic":
            if simulate_cost_spike:
                raise RuntimeError(
                    "Cost-spike simulation is only available in mock mode."
                )
            answer, input_tokens, output_tokens = await _call_anthropic(
                question,
                context,
            )
            cost = _provider_cost(input_tokens, output_tokens)
            span.set_attribute("gen_ai.system", "anthropic")
            span.set_attribute("gen_ai.request.model", MODEL_NAME)
            span.set_attribute("gen_ai.usage.input_tokens", input_tokens)
            span.set_attribute("gen_ai.usage.output_tokens", output_tokens)
            span.set_attribute("gen_ai.response.cost.usd", cost)
        else:
            input_tokens = _estimate_tokens(f"{question}\n{context}")
            if simulate_cost_spike:
                input_tokens = 100_000
            answer = (
                "The RAG pipeline retrieves passages before generation, records "
                "token usage and estimated cost, and supports user quality ratings."
            )
            output_tokens = _estimate_tokens(answer)
            cost = (
                input_tokens * INPUT_COST_PER_MILLION
                + output_tokens * OUTPUT_COST_PER_MILLION
            ) / 1_000_000
            span.set_attribute("gen_ai.system", "mock")
            span.set_attribute("gen_ai.request.model", MODEL_NAME)
            span.set_attribute("gen_ai.usage.input_tokens", input_tokens)
            span.set_attribute("gen_ai.usage.output_tokens", output_tokens)
            span.set_attribute("gen_ai.response.cost.usd", cost)

        LLM_INPUT_TOKENS.labels(MODEL_NAME).inc(input_tokens)
        LLM_OUTPUT_TOKENS.labels(MODEL_NAME).inc(output_tokens)
        LLM_COST_USD.labels(MODEL_NAME).inc(cost)
        span.set_attribute("llm.model", MODEL_NAME)
        span.set_attribute("llm.usage.input_tokens", input_tokens)
        span.set_attribute("llm.usage.output_tokens", output_tokens)
        span.set_attribute("llm.cost.usd", cost)
        return answer, input_tokens, output_tokens, cost
    except Exception as error:
        span.record_exception(error)
        span.set_status(Status(StatusCode.ERROR, str(error)))
        raise
    finally:
        LLM_DURATION.labels(MODEL_NAME).observe(
            time.perf_counter() - started_at
        )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/rag/ask")
async def ask(request: AskRequest) -> dict[str, object]:
    answer_id = str(uuid4())
    try:
        with TRACER.start_as_current_span("rag.pipeline") as pipeline_span:
            pipeline_span.set_attribute("rag.question.length", len(request.question))
            pipeline_span.set_attribute("rag.answer.id", answer_id)
            pipeline_span.set_attribute("llm.model", MODEL_NAME)
            pipeline_span.set_attribute("llm.mode", LLM_PROVIDER)

            with TRACER.start_as_current_span("rag.retrieval") as retrieval_span:
                documents = await _retrieve(
                    request.question,
                    retrieval_span,
                    request.sku,
                    request.simulate_delay_ms,
                )
                retrieval_span.set_attribute("rag.retrieval.top_k", len(documents))

            context = "\n".join(document["text"] for document in documents)
            with TRACER.start_as_current_span("llm.generate") as llm_span:
                answer, input_tokens, output_tokens, cost = await _call_llm(
                    request.question,
                    context,
                    llm_span,
                    simulate_error=request.simulate_error,
                    simulate_cost_spike=request.simulate_cost_spike,
                )

            RAG_REQUESTS.labels("success").inc()
            return {
                "answer_id": answer_id,
                "answer": answer,
                "model": MODEL_NAME,
                "usage": {
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "estimated_cost_usd": round(cost, 8),
                },
                "retrieved_documents": [document["id"] for document in documents],
                "trace_id": format(
                    trace.get_current_span().get_span_context().trace_id, "032x"
                ),
            }
    except Exception as error:
        RAG_REQUESTS.labels("error").inc()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="RAG generation failed. Inspect the exported trace for details.",
        ) from error


@app.post("/feedback", status_code=status.HTTP_202_ACCEPTED)
def feedback(request: FeedbackRequest) -> dict[str, str | int]:
    ANSWER_QUALITY.observe(request.score)
    return {"answer_id": request.answer_id, "recorded_score": request.score}


@app.get("/demo/cost-spike")
async def cost_spike() -> dict[str, object]:
    return await ask(
        AskRequest(
            question="How are tokens and costs measured?",
            simulate_cost_spike=True,
        )
    )
