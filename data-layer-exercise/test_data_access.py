"""Offline tests for the cache-aside repository."""

import json
import unittest

from data_access import CachedProductRepository, Product
from redis.exceptions import RedisError


def make_product(sku: str, price: str = "19.99") -> Product:
    return {
        "id": 1,
        "sku": sku,
        "name": "Sample product",
        "category": "books",
        "price": price,
        "stock": 10,
        "active": True,
        "created_at": "2026-01-01 00:00:00+00",
        "updated_at": "2026-01-01 00:00:00+00",
    }


class FakeStore:
    def __init__(self) -> None:
        self.products = {"SKU-000001": make_product("SKU-000001")}
        self.reads = 0

    def get_by_sku(self, sku: str) -> Product | None:
        self.reads += 1
        return self.products.get(sku)

    def update_price(self, sku: str, price: str) -> Product | None:
        product = self.products.get(sku)
        if product is None:
            return None
        updated = {**product, "price": price}
        self.products[sku] = updated
        return updated

    def delete(self, sku: str) -> bool:
        return self.products.pop(sku, None) is not None


class FakeCache:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.fail_reads = False
        self.fail_writes = False

    def get(self, key: str) -> str | None:
        if self.fail_reads:
            raise RedisError("Redis unavailable")
        return self.values.get(key)

    def set(self, key: str, value: str, *, ex: int) -> bool:
        if self.fail_writes:
            raise RedisError("Redis unavailable")
        self.values[key] = value
        self.ttls[key] = ex
        return True

    def delete(self, key: str) -> int:
        if self.fail_writes:
            raise RedisError("Redis unavailable")
        return int(self.values.pop(key, None) is not None)

    def close(self) -> None:
        pass


class CachedProductRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = FakeStore()
        self.cache = FakeCache()
        self.repository = CachedProductRepository(
            self.store, self.cache, ttl_seconds=30
        )

    def test_second_read_is_served_from_cache(self) -> None:
        first = self.repository.get_by_sku("SKU-000001")
        second = self.repository.get_by_sku("SKU-000001")
        self.assertEqual(first, second)
        self.assertEqual(self.store.reads, 1)
        self.assertEqual(self.cache.ttls["product:SKU-000001"], 30)

    def test_cache_miss_reads_database_and_caches_result(self) -> None:
        product = self.repository.get_by_sku("SKU-000001")
        self.assertEqual(product, make_product("SKU-000001"))
        self.assertEqual(
            json.loads(self.cache.values["product:SKU-000001"]), product
        )

    def test_update_invalidates_cache_and_next_read_is_fresh(self) -> None:
        self.repository.get_by_sku("SKU-000001")
        updated = self.repository.update_price("SKU-000001", "24.50")
        self.assertEqual(updated["price"], "24.50")
        self.assertNotIn("product:SKU-000001", self.cache.values)

        refreshed = self.repository.get_by_sku("SKU-000001")
        self.assertEqual(refreshed["price"], "24.50")
        self.assertEqual(self.store.reads, 2)

    def test_delete_invalidates_cached_product(self) -> None:
        self.repository.get_by_sku("SKU-000001")
        self.assertTrue(self.repository.delete("SKU-000001"))
        self.assertNotIn("product:SKU-000001", self.cache.values)
        self.assertIsNone(self.repository.get_by_sku("SKU-000001"))

    def test_malformed_cache_entry_falls_back_to_database(self) -> None:
        self.cache.values["product:SKU-000001"] = "{not valid json"
        product = self.repository.get_by_sku("SKU-000001")
        self.assertEqual(product, make_product("SKU-000001"))
        self.assertEqual(self.store.reads, 1)

    def test_redis_outage_falls_back_to_database(self) -> None:
        self.cache.fail_reads = True
        self.cache.fail_writes = True
        product = self.repository.get_by_sku("SKU-000001")
        self.assertEqual(product, make_product("SKU-000001"))
        self.assertEqual(self.store.reads, 1)


if __name__ == "__main__":
    unittest.main()
