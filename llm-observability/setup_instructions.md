# End-to-End Setup Instructions

This guide starts PostgreSQL, Redis, the Data Product API, the RAG API,
Prometheus, Grafana, and Jaeger on the local machine.

## Requirements

- Docker Desktop with the Linux container engine running, or Podman with a
  Compose provider.
- PowerShell.
- Internet access on first startup to download container images and Python
  dependencies.

If using Podman Compose, replace `docker compose` with `podman compose` in the
commands below.

## 1. Start the data services and Product API

From PowerShell:

```powershell
Set-Location 'D:\assignments\ai-llm-lab\data-layer-exercise'
docker compose up --build -d
docker compose ps
```

Wait for PostgreSQL and Redis to become healthy and the API container to start.
The API is available at `http://127.0.0.1:18200`.

Check it:

```powershell
Invoke-RestMethod -Uri 'http://127.0.0.1:18200/health'
Invoke-RestMethod -Uri 'http://127.0.0.1:18200/products/SKU-000001'
```

The database seeds products on its first start with a new, empty PostgreSQL
volume. Existing database volumes are preserved across restarts.

## 2. Start the observability stack

```powershell
Set-Location 'D:\assignments\ai-llm-lab\llm-observability'
docker compose up --build -d
docker compose ps
```

Wait for the RAG API health check to pass:

```powershell
Invoke-RestMethod -Uri 'http://127.0.0.1:18100/health'
```

The local services are:

| Service | URL |
| --- | --- |
| RAG API | `http://127.0.0.1:18100` |
| Data Product API | `http://127.0.0.1:18200` |
| Prometheus | `http://127.0.0.1:19100` |
| Grafana | `http://127.0.0.1:14100` |
| Jaeger | `http://127.0.0.1:16686` |

Grafana's local demo credentials are `admin` / `admin`. Keep this learning
stack bound to localhost; do not expose it to an untrusted network.

## 3. Generate an end-to-end trace

Run a product-backed request with a 750 ms synthetic delay:

```powershell
$body = @{
  question = 'Describe this product'
  sku = 'SKU-000001'
  simulate_delay_ms = 750
} | ConvertTo-Json

$response = Invoke-RestMethod -Method Post `
  -Uri 'http://127.0.0.1:18100/rag/ask' `
  -ContentType 'application/json' `
  -Body $body

$response | ConvertTo-Json -Depth 5
$response.trace_id
```

The request's `trace_id` is the correlation ID for spans in both APIs. In
Jaeger, select service `llm-observability`, open the trace, and inspect
`rag.retrieval`, the product API request, `product.lookup`, `redis.lookup`,
`postgres.lookup` (on a cache miss), `simulation.delay`, and `llm.generate`.

To check cache behavior, send the same product request twice. The first call
typically misses Redis and reads PostgreSQL; the next call should be a cache
hit while the cache entry is valid.

## 4. Check Prometheus and Grafana

Check Prometheus targets:

```powershell
Invoke-RestMethod -Uri 'http://127.0.0.1:19100/api/v1/targets' |
  ConvertTo-Json -Depth 8
```

Both `llm-observability` and `data-product-api` targets should report `up`.
You can also inspect the raw product metrics at
`http://127.0.0.1:18200/metrics`.

Open Grafana at `http://127.0.0.1:14100` and select the provisioned
**LLM and RAG Observability** dashboard. Generate a few requests first; latency
percentiles need samples over the selected time range.

The dashboard includes:

- RAG token usage, estimated cost, retrieval latency, answer-quality feedback,
  and error rate.
- Product API latency and cache hit ratio.
- Redis and PostgreSQL lookup latency.
- Synthetic delay latency.

## 5. Optional: use Anthropic

The default provider is a deterministic mock and does not require credentials.
To use Anthropic, create an untracked `.env` file in the
`llm-observability` directory:

```dotenv
LLM_PROVIDER=anthropic
LLM_MODEL=claude-sonnet-4-20250514
ANTHROPIC_API_KEY=your-anthropic-key
```

Use a model identifier available to your account. Do not commit `.env` or put
the API key into source files. Recreate the RAG API after changing the
environment:

```powershell
docker compose up --build -d app
```

## 6. Stop the services

Stop the observability stack:

```powershell
Set-Location 'D:\assignments\ai-llm-lab\llm-observability'
docker compose down
```

Stop the data services:

```powershell
Set-Location 'D:\assignments\ai-llm-lab\data-layer-exercise'
docker compose down
```

These commands preserve named volumes. Avoid `docker compose down -v` unless
you intentionally want to delete the stored Prometheus, Grafana, PostgreSQL,
or Redis state.

## Troubleshooting

- **Docker commands return HTTP 500 or cannot connect:** confirm Docker
  Desktop's Linux engine is running, then try `docker desktop restart` and
  `docker version`. Compose syntax validity alone does not mean the container
  engine is available.
- **A service is unhealthy or exits:** from its project directory, run
  `docker compose ps` and `docker compose logs --tail 100 <service>`.
- **Prometheus target is down:** confirm both stacks are running and check
  Prometheus at `/targets`. The product API target uses
  `host.docker.internal:18200`.
- **No trace appears:** generate a request, confirm its response includes
  `trace_id`, then check Jaeger service `llm-observability`. Check the RAG and
  product API logs for OTLP exporter errors.
- **No percentile appears yet:** send several requests and widen the
  Grafana time range. Percentiles are calculated by Prometheus from histogram
  buckets and need observations in the query window.
