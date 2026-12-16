# Code Flow Explained in Simple Language

This project demonstrates a PostgreSQL database, a Redis cache, and a Python
application that reads and changes product records.

## Big Picture

```mermaid
flowchart LR
    A[PowerShell startup script] --> B[PostgreSQL container]
    A --> C[Redis container]
    D[Python demo or tests] --> E[CachedProductRepository]
    E --> C
    E --> B
    C -->|Fast temporary copy| E
    B -->|Authoritative product data| E
```

```text
PowerShell startup script
        |
        v
PostgreSQL + Redis containers
        |
        v
Python demo or Python tests
        |
        v
CachedProductRepository
        |
        +-- Redis cache (fast, temporary)
        |
        +-- PostgreSQL store (authoritative, permanent)
```

Think of PostgreSQL as the main bookshelf and Redis as a small desk copy. Redis
is faster to check, but PostgreSQL is the real source of truth.

## 1. Starting the Services

The file `start.ps1`:

1. Reads settings from `.env`, or creates `.env` from `.env.example`.
2. Checks that Podman is available.
3. Creates a Podman network and persistent volumes.
4. Starts PostgreSQL and Redis containers.
5. Waits until both containers report that they are healthy.

The containers listen locally:

- PostgreSQL: `127.0.0.1:5432`
- Redis: `127.0.0.1:6379`

`stop.ps1` stops both containers without deleting their volumes. This preserves
the database and Redis data until the volumes are explicitly removed.

`compose.yaml` provides another way to start the same two services for an
environment with a Podman or Docker Compose provider.

## 2. Creating the Database

When PostgreSQL starts for the first time, it runs the SQL files mounted from
the `sql` directory.

### `sql/01_schema.sql`

This file creates the `products` table.

Important rules include:

- `id` is an automatically generated primary key.
- `sku` must be present and unique.
- `name` and `category` must be present.
- `price` cannot be negative.
- `stock` cannot be negative.
- `active` tells us whether the product is currently active.
- `created_at` and `updated_at` record timestamps.

It also creates a partial index for active products sorted by category and newest
creation time. This index supports the category-feed query.

### `sql/02_seed.sql`

This file generates 20,000 sample products with SKUs such as
`SKU-000001`.

After inserting the rows, it runs `ANALYZE`. This lets PostgreSQL collect
statistics so it can choose efficient query plans.

## 3. Inspecting SQL Queries

`sql/queries.sql` contains three examples:

1. **Exact SKU lookup**
   - Uses the unique index created for `sku`.
2. **Active category feed**
   - Finds active products in a category.
   - Sorts newest first and returns 20 rows.
   - May use the partial category index.
3. **Category totals**
   - Counts active products and calculates average price per category.

Each query uses `EXPLAIN (ANALYZE, BUFFERS)`, so it shows whether PostgreSQL
chose an index, how many rows it handled, and how much time it took.

## 4. Python Application Flow

The main Python file is `data_access.py`.

```text
demo.py
  -> create_repository()
  -> CachedProductRepository
       -> RedisProductCache
       -> PostgresProductStore
```

### Environment settings

`data_access.py` loads `.env` and uses these settings:

- `DATABASE_URL`: PostgreSQL connection address.
- `REDIS_URL`: Redis connection address.

If they are missing, it uses local development defaults.

### `PostgresProductStore`

This class talks directly to PostgreSQL.

- `get_by_sku(sku)` finds one product.
- `update_price(sku, price)` changes the price and updates `updated_at`.
- `delete(sku)` removes a product.

It uses parameter placeholders (`%s`) instead of inserting values directly into
SQL strings. This prevents SQL values from being interpreted as SQL commands.

### `RedisProductCache`

This class is a thin adapter for Redis:

- `get(key)` reads a value.
- `set(key, value, ex=60)` writes a value with a 60-second expiration.
- `delete(key)` removes a value.
- `close()` closes the Redis connection.

The cache key is:

```text
product:<sku>
```

For example: `product:SKU-000001`.

## 5. The Read Flow: Cache-Aside

```mermaid
flowchart TD
    A[Request product by SKU] --> B[Build Redis key: product:SKU]
    B --> C{Read Redis}
    C -->|Valid product found| D[Return cached product]
    C -->|Missing, malformed, or Redis unavailable| E[Read PostgreSQL]
    E -->|Product found| F[Save product in Redis for 60 seconds]
    F --> G[Return product]
    E -->|Product not found| H[Return None]
```

`CachedProductRepository.get_by_sku()` follows this process:

```text
Request product SKU
        |
        v
Build key: product:<sku>
        |
        v
Try Redis
        |
        +-- Valid matching value? --> Return cached product
        |
        +-- Missing or invalid value
        |
        v
Read PostgreSQL
        |
        +-- Product found?
        |       |
        |       v
        |   Save JSON copy in Redis for 60 seconds
        |       |
        |       v
        |   Return product
        |
        +-- Not found --> Return None

Redis error at any read step
        |
        v
Continue with PostgreSQL
```

The first request is a cache miss, so PostgreSQL supplies the product and Redis
stores a copy. The next request can usually be served directly from Redis.

The code also rejects cached JSON that is:

- Malformed JSON.
- Not a dictionary.
- For a different SKU than the one requested.

In those cases, it falls back to PostgreSQL and replaces the bad cache entry.

## 6. Update and Delete Flow

```mermaid
flowchart TD
    A[Update or delete request] --> B[Change PostgreSQL first]
    B --> C{Database operation succeeded?}
    C -->|No| D[Return None or False]
    C -->|Yes| E[Delete product:SKU from Redis]
    E --> F[Next read fetches fresh PostgreSQL data]
```

### Updating a price

```text
Update requested
        |
        v
Update PostgreSQL first
        |
        v
Did PostgreSQL find and update the product?
        |
        +-- Yes --> Delete product:<sku> from Redis
        |
        +-- No  --> Return None
```

The database update happens first. Only after it succeeds does the repository
remove the old Redis copy.

### Deleting a product

```text
Delete requested
        |
        v
Delete from PostgreSQL
        |
        v
Did PostgreSQL delete a row?
        |
        +-- Yes --> Delete product:<sku> from Redis
        |
        +-- No  --> Return False
```

If Redis invalidation fails, the old cached value may remain for at most the
configured TTL. The default TTL is 60 seconds.

## 7. Running the Demo

`demo.py` accepts a SKU as a command-line argument:

```powershell
python .\demo.py SKU-000001
```

Its flow is:

1. Parse the SKU argument.
2. Create the PostgreSQL and Redis repository.
3. Ask the repository for the product.
4. Print the product as formatted JSON.
5. Close the Redis connection.

Run the command twice. The first run reads PostgreSQL and fills Redis. The
second run should read the Redis copy.

## 8. Offline Tests

`test_data_access.py` tests the repository with fake store and cache objects.
No containers are required for these tests.

The test suite covers:

- Returning the second read from cache.
- Reading and caching a cache miss.
- Invalidating the cache after a price update.
- Invalidating the cache after a delete.
- Falling back when cached JSON is malformed.
- Falling back to PostgreSQL during a Redis read/write failure.

The fake objects track database reads and cache values, making it easy to verify
that the cache is being used correctly.

## 9. Failure Behavior

The repository is designed so Redis is an optimization, not a requirement.

| Failure | Result |
| --- | --- |
| Redis read fails | Read PostgreSQL instead |
| Redis write fails | Return the PostgreSQL result |
| Redis invalidation fails | Log a warning; old cache expires after TTL |
| PostgreSQL read/update/delete fails | The database operation raises a connection or SQL error |
| Product is missing | Return `None` or `False` where appropriate |

Redis improves read speed but is not authoritative. PostgreSQL remains the
source of truth.
