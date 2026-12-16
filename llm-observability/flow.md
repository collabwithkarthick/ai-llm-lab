# End-to-End Request Flow

This exercise connects the RAG API to the product API backed by Redis and
PostgreSQL. OpenTelemetry traces the request across both services, Prometheus
scrapes service metrics, and Grafana displays the metrics.

## Architecture

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant RAG as RAG API (FastAPI)
    participant Product as Data Product API
    participant Redis
    participant Postgres
    participant LLM as Mock or Anthropic
    participant Prom as Prometheus
    participant Grafana
    participant Jaeger

    User->>RAG: POST /rag/ask (question, sku, simulate_delay_ms)
    Note over RAG: OpenTelemetry starts request trace
    RAG->>RAG: rag.pipeline
    RAG->>RAG: rag.retrieval
    RAG->>Product: GET /products/{sku}?delay_ms=...
    Note over Product: Continue propagated trace context
    Product->>Product: product.lookup
    Product->>Redis: redis.lookup (product:{sku})
    alt Cache hit
        Redis-->>Product: Cached product
    else Cache miss or Redis read failure
        Redis-->>Product: Miss or unavailable
        Product->>Postgres: postgres.lookup
        Postgres-->>Product: Product record
        Product->>Redis: Cache product (if available)
    end
    opt Delay requested
        Product->>Product: simulation.delay
    end
    Product-->>RAG: Product details and cache_hit
    RAG->>LLM: llm.generate with retrieved context
    LLM-->>RAG: Answer and token usage
    RAG-->>User: Answer, usage, answer_id, trace_id

    par Metrics scrape
        Prom->>RAG: GET /metrics
        Prom->>Product: GET /metrics
    and Dashboard query
        Grafana->>Prom: PromQL query
        Prom-->>Grafana: Query result
    and Trace export
        RAG-->>Jaeger: OTLP spans
        Product-->>Jaeger: OTLP spans
    end
```

## Following a request

1. The caller submits a question and optionally a product `sku` and
   `simulate_delay_ms` to `POST /rag/ask`.
2. The RAG API creates a pipeline span, then calls the product API during
   retrieval. HTTP instrumentation propagates trace context to that service.
3. The product API checks Redis. On a miss, it reads PostgreSQL and attempts to
   cache the result. The trace shows `redis.lookup`, and, for misses,
   `postgres.lookup`.
4. If requested, `simulation.delay` represents a bounded artificial wait. The
   product API returns the record and whether it was a cache hit.
5. The RAG API gives the retrieved product context to the configured LLM
   provider. It returns an answer and the trace ID.
6. Both APIs export spans to Jaeger using OTLP. Prometheus separately scrapes
   each API's `/metrics` endpoint. Grafana queries Prometheus to display
   latency, cache behavior, token usage, cost, and errors.

Jaeger answers “which spans took time in this request?” Prometheus and Grafana
show aggregate trends over time. Prometheus calculates p95 latency from
histogram buckets; the corresponding Grafana panels are configured in
`dashboard.json`.

## Trace and metrics backends

- **Trace ID:** OpenTelemetry generates a trace ID for a new incoming request
  when there is no valid upstream trace context. Instrumentation propagates
  that context to the product API, where its spans share the trace ID. The
  `trace_id` in a successful RAG response can be searched in Jaeger.
- **Jaeger:** receives OTLP spans from both APIs at
  `http://127.0.0.1:4318/v1/traces` on the host (inside Compose, the collector
  is `jaeger:4318`).
- **Prometheus:** scrapes the RAG API and product API on a five-second
  interval. Its targets and PromQL queries are configured in
  `prometheus.yml` and the Grafana dashboard.
- **Grafana:** reads from Prometheus and displays the provisioned
  **LLM and RAG Observability** dashboard.

## Useful spans and metrics

| What to inspect | Trace span | Prometheus metric |
| --- | --- | --- |
| Whole product request | `product.lookup` | `product_lookup_duration_seconds` |
| Redis read | `redis.lookup` | `redis_lookup_duration_seconds` |
| PostgreSQL read | `postgres.lookup` | `postgres_lookup_duration_seconds` |
| Synthetic wait | `simulation.delay` | `product_simulated_delay_seconds` |
| Cache behavior | `product.lookup` attribute `product.cache_hit` | `product_lookups_total{cache_hit=...}` |
| RAG retrieval | `rag.retrieval` | `rag_retrieval_duration_seconds` |
| LLM generation | `llm.generate` | `llm_call_duration_seconds` |

Use the trace for an individual request and the Grafana panels for latency
distributions over a time window. A large product API duration with a small
Redis and PostgreSQL duration usually points to the simulated delay or other
API/network overhead; a large `llm.generate` span points to model latency.
