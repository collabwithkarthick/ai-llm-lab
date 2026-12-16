-- Exact lookup: products_sku_key (the UNIQUE constraint's index).
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, sku, name, category, price, stock, active
FROM products
WHERE sku = 'SKU-000001';

-- Active category feed: products_active_category_created_idx.
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, sku, name, category, price, stock, active, created_at
FROM products
WHERE active = TRUE AND category = 'books'
ORDER BY created_at DESC
LIMIT 20;

-- Compare an indexed category filter with an aggregate over all rows.
EXPLAIN (ANALYZE, BUFFERS)
SELECT category, COUNT(*) AS product_count, AVG(price) AS average_price
FROM products
WHERE active = TRUE
GROUP BY category;

-- List the indexes PostgreSQL created for the exercise.
SELECT indexname, indexdef
FROM pg_indexes
WHERE schemaname = 'public' AND tablename = 'products'
ORDER BY indexname;
