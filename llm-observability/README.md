# LLM Observability

A local RAG demo with OpenTelemetry trace spans, Prometheus token/cost/latency
metrics, Grafana dashboard provisioning, and Prometheus alert rules. The
included LLM adapter is deterministic and mock-only so the project runs
without API keys or external model calls.

It can also call Anthropic Claude directly through the native Anthropic SDK.
Provider credentials and model settings are supplied through environment
variables; provider-reported usage is recorded when enabled.

See [flow.md](flow.md) for the Mermaid end-to-end request diagram and
[setup_instructions.md](setup_instructions.md) for the complete local stack
setup and troubleshooting steps.

## Start the stack

From this directory:

```powershell
docker compose up --build -d
docker compose ps
curl.exe -fsS http://127.0.0.1:18100/health
```

With Podman Compose, use `podman compose` instead of `docker compose`.

- RAG API: `http://127.0.0.1:18100`
- Prometheus and alert status: `http://127.0.0.1:19100`
- Grafana: `http://127.0.0.1:14100`
- Jaeger traces: `http://127.0.0.1:16686`

Grafana's local-demo login is `admin` / `admin`; do not expose this learning
stack to an untrusted network.

## Run a traced RAG request

```powershell
$body = @{
  question = "How are token usage and costs measured?"
} | ConvertTo-Json
Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:18100/rag/ask `
  -ContentType "application/json" `
  -Body $body
```

The response contains the answer ID, retrieved document IDs, `trace_id`, token
usage, and an estimated cost. In Jaeger, select service
`llm-observability` to inspect the `rag.pipeline` trace and its
`rag.retrieval` and `llm.generate` child spans. Spans include durations,
document IDs, model, usage, and cost, but do not include the raw question,
prompt, or answer.

Input/output token counts use a simple character-based estimate in the
deterministic mock. Cost uses `INPUT_COST_PER_MILLION` and
`OUTPUT_COST_PER_MILLION` (defaults: $0.15 and $0.60); these values are
illustrative, not a quote from a real provider. Anthropic usage is reported
by the provider, while cost is calculated from the configured per-million-token
prices.

## Use Anthropic Claude directly

Set `LLM_PROVIDER=anthropic` and `LLM_MODEL` to an Anthropic Claude model,
then provide `ANTHROPIC_API_KEY`:

### Anthropic Claude test

Do not add the API key to source files or Docker Compose. Create `.env` in
this project directory:

```dotenv
LLM_PROVIDER=anthropic
LLM_MODEL=claude-sonnet-4-20250514
ANTHROPIC_API_KEY=your-anthropic-key
```

Then start the stack:

```powershell
docker compose up --build -d
$body = @{
  question = "How are token usage and costs measured?"
} | ConvertTo-Json
Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:18100/rag/ask `
  -ContentType "application/json" `
  -Body $body
```

The model name must match a Claude model available to your Anthropic account.
Confirm or adjust `LLM_MODEL` for the exact model identifier. If your key is
instead stored in your shell, set `$env:ANTHROPIC_API_KEY` before running
`docker compose up`; the Compose file passes it into the app container.

The mock remains the default. To explicitly select it:

```powershell
$env:LLM_PROVIDER = "mock"
$env:LLM_MODEL = "mock-grounded-llm"
```

## Dashboard and answer quality

Open Grafana and select the provisioned **LLM and RAG Observability**
dashboard. It shows estimated spend, input/output token rates, p95 retrieval
latency, user-rated answer quality, and RAG error rate.

Quality is measured from explicit feedback, not inferred from response text.
Use the `answer_id` from a successful answer:

```powershell
$feedback = '{"answer_id":"REPLACE_WITH_ANSWER_ID","score":4}'
curl.exe -sS -X POST http://127.0.0.1:18100/feedback `
  -H "Content-Type: application/json" -d $feedback
```

Scores must be from 1 to 5.

## Trigger and inspect alerts

Prometheus loads two alert rules from `alerts.yml`:

- `LLMTokenCostSpike`: estimated token spend exceeds $0.01 in five minutes.
- `RAGHighErrorRate`: at least two failures and more than 25% failures over
  five minutes.

The rules stay pending for 15 seconds before firing. Inspect **Prometheus >
Alerts** at `http://127.0.0.1:19100/alerts`.

Trigger a cost spike with the clearly marked synthetic endpoint:

```powershell
curl.exe -fsS http://127.0.0.1:18100/demo/cost-spike
```

This simulates a 100,000-token input; it does not contact a provider. Trigger
failed requests twice (or more) to exercise the error-rate rule:

```powershell
$body = '{"question":"Explain token costs","simulate_error":true}'
1..3 | ForEach-Object {
  curl.exe -sS -X POST http://127.0.0.1:18100/rag/ask `
    -H "Content-Type: application/json" -d $body
}
```

The app returns HTTP 502 and exports an error-marked `llm.generate` span for
each simulated failure. Prometheus rules expose alert state in its UI; a
notification receiver is intentionally not configured in this local exercise.

## End-to-end product retrieval and delay debugging

Start the data-layer API first, then start this observability stack:

```powershell
cd ..\data-layer-exercise
docker compose up --build -d

cd ..\llm-observability
docker compose up --build -d
```

Send a traced RAG request that retrieves a real product through the Redis
cache-aside API:

```powershell
$body = @{
  question = "Describe this data-layer product"
  sku = "SKU-000001"
  simulate_delay_ms = 750
} | ConvertTo-Json
Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:18100/rag/ask `
  -ContentType "application/json" `
  -Body $body
```

The returned `trace_id` identifies the complete request in Jaeger. The trace
contains `rag.pipeline`, `rag.retrieval`, and `llm.generate` spans plus HTTP
calls and the data API's `product.lookup` span. `product.cache_hit` identifies
Redis hits versus PostgreSQL-backed misses, and `product.requested_delay_ms`
isolates the synthetic delay from measured lookup latency.

## Prometheus and Grafana metrics

The observability stack scrapes both the RAG app and the data product API.
Prometheus is available at `http://127.0.0.1:19100` and Grafana at
`http://127.0.0.1:14100`.

The Grafana dashboard includes cache hit ratio, Redis p95 lookup latency,
PostgreSQL p95 lookup latency, end-to-end product API p95 latency, and
synthetic-delay p95. Generate cache hits and misses, then compare:

```powershell
curl.exe -fsS "http://127.0.0.1:18200/products/SKU-000001?delay_ms=750"
curl.exe -fsS "http://127.0.0.1:18200/products/SKU-000001?delay_ms=750"

Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:18100/rag/ask `
  -ContentType "application/json" `
  -Body '{"question":"Describe this product","sku":"SKU-000001","simulate_delay_ms":750}'
```

## Tests and shutdown

```powershell
python -m pip install -r requirements.txt
python -m unittest -v
docker compose down
```

Use `podman compose down` with Podman. Named volumes preserve Prometheus and
Grafana state; `docker compose down -v` removes that state.
