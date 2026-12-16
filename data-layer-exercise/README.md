# Data Layer Exercise — PostgreSQL and Redis

This exercise starts PostgreSQL and Redis with Podman, creates and
indexes a seeded `products` table, inspects query plans, and demonstrates a
Redis cache-aside repository for frequently accessed products.

## Requirements and startup

- Podman Desktop / Podman machine with the Podman CLI available on `PATH`.
- Python 3.10 or later for the Python example.

From `D:\assignments\data-layer-exercise` in PowerShell:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\start.ps1
podman ps
```

The process-scoped execution-policy option does not change the system policy.
The startup script copies `.env.example` to `.env` if needed and reads the
PostgreSQL settings from that file.

PostgreSQL listens on `127.0.0.1:5432`; Redis listens on `127.0.0.1:6379`.
Ports are bound to loopback for local development. The script creates a
Podman network and named volumes and starts both containers. On first startup,
PostgreSQL runs the mounted initialization scripts and seeds 20,000 sample
products. The initialization scripts only run automatically for a new, empty
PostgreSQL volume.

Stop the containers and preserve data:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\stop.ps1
```

Restart them with `.\start.ps1`. To completely reset this disposable exercise,
first stop the containers, then remove only its named containers and volumes:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\stop.ps1
podman rm data-layer-exercise-postgres data-layer-exercise-redis
podman volume rm data_layer_postgres_data data_layer_redis_data
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\start.ps1
```

Removing the named volumes permanently deletes the exercise database and
Redis data. Do not run these reset commands if you want to keep that data.

## Schema and indexes

The schema is in [`sql/01_schema.sql`](sql/01_schema.sql). It adds:

- A generated primary key and unique `sku` constraint/index.
- Non-null product attributes and checks against negative price or stock.
- A partial composite index on `(category, created_at DESC)` for active
  products, matching the category-feed query.

The [`sql/02_seed.sql`](sql/02_seed.sql) script inserts 20,000 reproducible
sample rows and runs `ANALYZE`.

## Inspect query plans with EXPLAIN

Run the exact-lookup, category-feed, and aggregate plans:

```powershell
Get-Content .\sql\queries.sql | podman exec -i data-layer-exercise-postgres psql -U exercise -d data_layer
```

Look at the plan node (`Index Scan`, `Bitmap Heap Scan`, or `Seq Scan`),
estimated versus actual rows, planning/execution time, and shared buffer hits
and reads. `EXPLAIN ANALYZE` executes the query. The unique `sku` lookup should
normally use the unique index; the active-category query can use the partial
composite index. PostgreSQL may choose a sequential scan when it estimates
that scanning the table is cheaper. Plan choices depend on statistics, data
distribution, and PostgreSQL version—not merely on whether an index exists.

## Redis cache layer

Install the Python dependencies and load the example environment:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Get-Content .\.env | ForEach-Object {
  if ($_ -match '^([^#=]+)=(.*)$') {
    Set-Item -Path "Env:$($matches[1])" -Value $matches[2]
  }
}
```

Read a seeded product:

```powershell
python .\demo.py SKU-000001
```

`CachedProductRepository` first checks the Redis key `product:<sku>`. On a
cache miss or Redis read failure it reads PostgreSQL; successful results are
cached for 60 seconds. Price updates and deletes invalidate the matching key
after the database operation succeeds. If invalidation fails, the old value
can persist until the TTL expires. Redis failures are logged and reads fall
back to PostgreSQL.

## Product API and observability

The data exercise exposes the cached product repository through FastAPI:

```powershell
docker compose up --build -d
curl.exe -fsS http://127.0.0.1:18200/products/SKU-000001
curl.exe -fsS "http://127.0.0.1:18200/products/SKU-000001?delay_ms=750"
```

The first request normally reads PostgreSQL and populates Redis; the next
request is a Redis cache hit. `delay_ms` is a bounded synthetic delay used to
debug total, API, cache, and database latency. The API exports OTLP traces and
adds `product.cache_hit`, `product.requested_delay_ms`, and lookup timing
attributes.

In Jaeger, the API lookup is separated into `redis.lookup`,
`postgres.lookup`, and `simulation.delay` child spans. This identifies whether
time is spent on the cache, PostgreSQL, or the synthetic delay rather than
only measuring the complete product API request.

Prometheus also scrapes `http://127.0.0.1:18200/metrics` and exports:

- `product_lookups_total{cache_hit,status}` for cache hit/not-found rates.
- `product_lookup_duration_seconds` for end-to-end API latency.
- `redis_lookup_duration_seconds` for Redis latency.
- `postgres_lookup_duration_seconds` for PostgreSQL latency.
- `product_simulated_delay_seconds` for configured synthetic delay.

Open Grafana at `http://127.0.0.1:14100` and select the
**LLM and RAG Observability** dashboard. The product cache, Redis, PostgreSQL,
and synthetic-delay panels compare real lookup stages against the configured
delay.

## Tests

```powershell
python -m unittest -v
```

The cache-layer tests use in-memory fakes and do not require running containers.
Start the services with the command above before running `demo.py`. A
`compose.yaml` is also included for environments with a Podman Compose provider
installed.

## Exercise trade-offs

- **Cache-aside:** simple and keeps PostgreSQL authoritative, but the first
  read misses the cache and concurrent misses may stampede the database.
- **TTL plus invalidation:** invalidation makes successful updates visible
  immediately when Redis is healthy; TTL bounds staleness when it is not.
- **Redis outage:** availability is favored by falling back to PostgreSQL,
  which may increase database load. In production, add connection timeouts,
  metrics, and a database-load protection strategy.
- **Indexes:** improve matching lookups and ordered feeds while adding storage
  and write overhead. Validate actual workload plans before adding indexes.
- **Development-only credentials:** this Compose setup uses a local example
  password and no Redis authentication. Replace both and use private networking
  and secret management for any shared or production deployment.
