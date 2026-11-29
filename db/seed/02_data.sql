-- Deterministic demo data. Same seed => same rows on every rebuild, on the target and the sandbox template.
-- Sizes are tuned so the slow demo queries take long enough to show a clear speedup on a laptop.
-- Hard cases are seeded on purpose: NULL customer_id (guests), duplicate emails, NULL referred_by,
-- many orders sharing one created_at, and orders exactly at / just before local midnight around the
-- 2026-03-08 US daylight-saving switch (a 23-hour day in America/Los_Angeles).

SET TIME ZONE 'America/Los_Angeles';
SELECT setseed(0.20261128);

-- ---------------------------------------------------------------- customers (200k)
INSERT INTO customers (id, email, name, region, referred_by, created_at)
SELECT g,
       CASE WHEN r_dup < 0.01 THEN 'shared' || (g % 500) || '@example.test'   -- ~1% share an email
            ELSE 'customer' || g || '@example.test' END,
       'Customer ' || g,
       (ARRAY['west','east','north','south','central'])[1 + floor(r_region * 5)::int],
       CASE WHEN r_ref < 0.35 THEN NULL ELSE 1 + floor(r_ref_id * 200000)::bigint END,
       TIMESTAMPTZ '2023-01-01 00:00:00' + floor(r_ts * 730 * 86400) * INTERVAL '1 second'
FROM (
    SELECT g, random() AS r_dup, random() AS r_region, random() AS r_ref, random() AS r_ref_id, random() AS r_ts
    FROM generate_series(1, 200000) AS g
    OFFSET 0
) s;

-- ---------------------------------------------------------------- products (10k)
INSERT INTO products (id, sku, name, category, price, discontinued)
SELECT g,
       'SKU-' || lpad(g::text, 6, '0'),
       'Product ' || g,
       'category_' || lpad((1 + floor(r_cat * 20)::int)::text, 2, '0'),
       round((2 + r_price * 298)::numeric, 2),
       r_disc < 0.05
FROM (
    SELECT g, random() AS r_cat, random() AS r_price, random() AS r_disc
    FROM generate_series(1, 10000) AS g
    OFFSET 0
) s;

-- ---------------------------------------------------------------- orders (3M bulk)
-- created_at: uniform over 2025-01-01 .. 2026-11-01 local time, whole seconds (natural duplicates).
-- customer_id: skewed toward low ids; 2% guests (NULL).
INSERT INTO orders (id, customer_id, status, total, created_at, ship_region, coupon_code)
SELECT g,
       CASE WHEN r_guest < 0.02 THEN NULL ELSE 1 + floor(power(r_cust, 2) * 200000)::bigint END,
       CASE WHEN r_status < 0.70 THEN 'completed'
            WHEN r_status < 0.82 THEN 'shipped'
            WHEN r_status < 0.90 THEN 'pending'
            WHEN r_status < 0.96 THEN 'cancelled'
            ELSE 'refunded' END,
       round((5 + r_total * 495)::numeric, 2),
       TIMESTAMPTZ '2025-01-01 00:00:00' + floor(r_ts * 669 * 86400) * INTERVAL '1 second',
       (ARRAY['west','east','north','south','central'])[1 + floor(r_region * 5)::int],
       CASE WHEN r_coupon < 0.85 THEN NULL ELSE 'C' || (1 + floor(r_coupon * 1000)::int) END
FROM (
    SELECT g, random() AS r_guest, random() AS r_cust, random() AS r_status, random() AS r_total,
              random() AS r_ts, random() AS r_region, random() AS r_coupon
    FROM generate_series(1, 3000000) AS g
    OFFSET 0
) s;

-- ---------------------------------------------------------------- hard cases (ids above 3,000,000)
-- (a) Customer 4821 is a heavy buyer, and 25 of their completed orders share one exact created_at,
--     so any LIMIT query on them needs a unique tie-breaker (id) to be deterministic.
INSERT INTO orders (id, customer_id, status, total, created_at, ship_region, coupon_code)
SELECT 3000000 + g, 4821,
       CASE WHEN g % 5 = 0 THEN 'shipped' ELSE 'completed' END,
       round((20 + (g * 7 % 300))::numeric, 2),
       TIMESTAMPTZ '2025-02-01 09:00:00' + (g * INTERVAL '17 hours'),
       'west', NULL
FROM generate_series(1, 300) AS g;

INSERT INTO orders (id, customer_id, status, total, created_at, ship_region, coupon_code)
SELECT 3000300 + g, 4821, 'completed', round((50 + g)::numeric, 2),
       TIMESTAMPTZ '2026-10-15 12:00:00', 'west', NULL
FROM generate_series(1, 25) AS g;

-- (b) Midnight / DST boundaries around 2026-03-08 (local). Includes guest orders (NULL customer_id).
INSERT INTO orders (id, customer_id, status, total, created_at, ship_region, coupon_code)
SELECT 3000400 + row_number() OVER (), c.cust, 'completed', 42.00, b.ts, 'central', NULL
FROM (VALUES
        (TIMESTAMPTZ '2026-03-07 23:59:59.999999'),
        (TIMESTAMPTZ '2026-03-08 00:00:00'),
        (TIMESTAMPTZ '2026-03-08 01:59:59'),
        (TIMESTAMPTZ '2026-03-08 03:00:00'),          -- first instant after the skipped hour
        (TIMESTAMPTZ '2026-03-08 16:00:00'),          -- 00:00 UTC on 2026-03-09
        (TIMESTAMPTZ '2026-03-08 23:59:59.999999'),
        (TIMESTAMPTZ '2026-03-09 00:00:00'),
        (TIMESTAMPTZ '2026-03-07 16:00:00')           -- 00:00 UTC on 2026-03-08
     ) AS b(ts)
CROSS JOIN (VALUES (4821::bigint), (77::bigint), (NULL::bigint), (150000::bigint), (9::bigint)) AS c(cust);

-- ---------------------------------------------------------------- order_items (~6M)
INSERT INTO order_items (order_id, line_no, product_id, quantity, unit_price)
SELECT o.id, l.line_no,
       1 + floor(random() * 10000)::bigint,
       1 + floor(random() * 5)::int,
       round((2 + random() * 298)::numeric, 2)
FROM orders o
CROSS JOIN LATERAL generate_series(1, 1 + ((o.id * 7) % 3)::int) AS l(line_no);

-- ---------------------------------------------------------------- constraints after load (faster)
ALTER TABLE customers   ADD CONSTRAINT customers_referred_by_fkey FOREIGN KEY (referred_by) REFERENCES customers(id);
ALTER TABLE orders      ADD CONSTRAINT orders_customer_id_fkey    FOREIGN KEY (customer_id) REFERENCES customers(id);
ALTER TABLE order_items ADD CONSTRAINT order_items_order_id_fkey  FOREIGN KEY (order_id)    REFERENCES orders(id);
ALTER TABLE order_items ADD CONSTRAINT order_items_product_id_fkey FOREIGN KEY (product_id) REFERENCES products(id);

VACUUM (ANALYZE) customers, products, orders, order_items;
