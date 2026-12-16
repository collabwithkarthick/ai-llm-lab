INSERT INTO products (sku, name, category, price, stock, active, created_at)
SELECT
    'SKU-' || LPAD(series::TEXT, 6, '0'),
    'Sample product ' || series,
    (ARRAY['books', 'electronics', 'home', 'sports'])[((series - 1) % 4) + 1],
    ROUND((10 + (series % 990) * 1.37)::NUMERIC, 2),
    series % 250,
    series % 20 <> 0,
    NOW() - (series || ' minutes')::INTERVAL
FROM GENERATE_SERIES(1, 20000) AS series
ON CONFLICT (sku) DO NOTHING;

ANALYZE products;
