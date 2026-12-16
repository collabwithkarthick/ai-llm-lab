"""PostgreSQL product access with a Redis cache-aside layer."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Protocol

import psycopg
from dotenv import load_dotenv
from opentelemetry import trace
from psycopg.rows import dict_row
from prometheus_client import Histogram
from redis import Redis
from redis.exceptions import RedisError


load_dotenv(Path(__file__).resolve().parent / ".env")
logger = logging.getLogger(__name__)
TRACER = trace.get_tracer("data-layer-exercise.cache")
CACHE_TTL_SECONDS = 60
REDIS_LOOKUP_DURATION = Histogram(
    "redis_lookup_duration_seconds",
    "Redis product lookup latency",
    buckets=(0.0001, 0.0005, 0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25),
)
POSTGRES_LOOKUP_DURATION = Histogram(
    "postgres_lookup_duration_seconds",
    "PostgreSQL product lookup latency",
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1),
)
PRODUCT_COLUMNS = """
    id, sku, name, category, price::TEXT AS price, stock, active,
    created_at::TEXT AS created_at, updated_at::TEXT AS updated_at
"""

Product = dict[str, object]


class ProductStore(Protocol):
    def get_by_sku(self, sku: str) -> Product | None: ...

    def update_price(self, sku: str, price: str) -> Product | None: ...

    def delete(self, sku: str) -> bool: ...


class ProductCache(Protocol):
    def get(self, key: str) -> str | None: ...

    def set(self, key: str, value: str, *, ex: int) -> object: ...

    def delete(self, key: str) -> object: ...

    def close(self) -> None: ...

class PostgresProductStore:
    """Execute parameterized product queries against PostgreSQL."""

    def __init__(self, database_url: str | None = None) -> None:
        self.database_url = database_url or os.getenv(
            "DATABASE_URL",
            "postgresql://exercise:local-only-password@127.0.0.1:5432/data_layer",
        )

    def get_by_sku(self, sku: str) -> Product | None:
        with psycopg.connect(self.database_url, row_factory=dict_row) as connection:
            row = connection.execute(
                f"SELECT {PRODUCT_COLUMNS} FROM products WHERE sku = %s",
                (sku,),
            ).fetchone()
        return dict(row) if row is not None else None

    def update_price(self, sku: str, price: str) -> Product | None:
        with psycopg.connect(self.database_url, row_factory=dict_row) as connection:
            row = connection.execute(
                f"""
                UPDATE products
                SET price = %s, updated_at = NOW()
                WHERE sku = %s
                RETURNING {PRODUCT_COLUMNS}
                """,
                (price, sku),
            ).fetchone()
        return dict(row) if row is not None else None

    def delete(self, sku: str) -> bool:
        with psycopg.connect(self.database_url) as connection:
            cursor = connection.execute(
                "DELETE FROM products WHERE sku = %s",
                (sku,),
            )
        return cursor.rowcount > 0


class RedisProductCache:
    """Small adapter around a Redis client."""

    def __init__(self, redis_url: str | None = None) -> None:
        self.client = Redis.from_url(
            redis_url or os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"),
            decode_responses=True,
        )

    def get(self, key: str) -> str | None:
        return self.client.get(key)

    def set(self, key: str, value: str, *, ex: int) -> object:
        return self.client.set(key, value, ex=ex)

    def delete(self, key: str) -> object:
        return self.client.delete(key)

    def close(self) -> None:
        self.client.close()


class CachedProductRepository:
    """Cache-aside reads and post-commit invalidation for product mutations."""

    def __init__(
        self,
        store: ProductStore,
        cache: ProductCache,
        ttl_seconds: int = CACHE_TTL_SECONDS,
    ) -> None:
        if ttl_seconds < 1:
            raise ValueError("Cache TTL must be at least one second.")
        self.store = store
        self.cache = cache
        self.ttl_seconds = ttl_seconds
        self.last_cache_hit = False

    @staticmethod
    def _cache_key(sku: str) -> str:
        return f"product:{sku}"

    def get_by_sku(self, sku: str) -> Product | None:
        key = self._cache_key(sku)
        self.last_cache_hit = False
        with TRACER.start_as_current_span("redis.lookup") as cache_span:
            cache_span.set_attribute("cache.key", key)
            cache_available = True
            cache_started = time.perf_counter()
            try:
                cached = self.cache.get(key)
            except RedisError as error:
                logger.warning("Redis read failed; using PostgreSQL: %s", error)
                cached = None
                cache_available = False
                cache_span.set_attribute("cache.available", False)
                cache_span.record_exception(error)
            finally:
                REDIS_LOOKUP_DURATION.observe(time.perf_counter() - cache_started)

            if cached is not None:
                try:
                    product = json.loads(cached)
                    if isinstance(product, dict) and product.get("sku") == sku:
                        self.last_cache_hit = True
                        cache_span.set_attribute("cache.hit", True)
                        cache_span.set_attribute("cache.available", True)
                        return product
                    logger.warning("Ignoring invalid cache entry for %s.", sku)
                except json.JSONDecodeError:
                    logger.warning("Malformed cache entry for %s.", sku)

            cache_span.set_attribute("cache.hit", False)
            cache_span.set_attribute("cache.available", cache_available)

        with TRACER.start_as_current_span("postgres.lookup") as database_span:
            database_span.set_attribute("db.system", "postgresql")
            database_span.set_attribute("product.sku", sku)
            database_started = time.perf_counter()
            try:
                product = self.store.get_by_sku(sku)
            finally:
                POSTGRES_LOOKUP_DURATION.observe(
                    time.perf_counter() - database_started
                )
            database_span.set_attribute("product.found", product is not None)
        if product is not None:
            try:
                self.cache.set(
                    key,
                    json.dumps(product, separators=(",", ":")),
                    ex=self.ttl_seconds,
                )
            except RedisError as error:
                logger.warning("Redis write failed; returning PostgreSQL result: %s", error)
        return product

    def update_price(self, sku: str, price: str) -> Product | None:
        product = self.store.update_price(sku, price)
        if product is not None:
            self._invalidate(sku)
        return product

    def delete(self, sku: str) -> bool:
        deleted = self.store.delete(sku)
        if deleted:
            self._invalidate(sku)
        return deleted

    def _invalidate(self, sku: str) -> None:
        try:
            self.cache.delete(self._cache_key(sku))
        except RedisError as error:
            logger.warning(
                "Redis invalidation failed for %s; the old value can persist "
                "for at most %d seconds: %s",
                sku,
                self.ttl_seconds,
                error,
            )


def create_repository() -> CachedProductRepository:
    """Create the PostgreSQL and Redis adapters using environment URLs."""
    return CachedProductRepository(PostgresProductStore(), RedisProductCache())
