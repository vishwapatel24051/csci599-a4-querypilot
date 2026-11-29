-- Approval records and versioned saved queries live in the TARGET database (owned by executor),
-- so consuming an approval token and applying the change commit in one transaction.
-- agent_ro has no access to schema qp.

CREATE TABLE qp.saved_queries (
    id          bigserial   PRIMARY KEY,
    query_key   text        NOT NULL,
    version     int         NOT NULL CHECK (version >= 1),
    title       text        NOT NULL,
    sql_text    text        NOT NULL,
    sql_sha256  text        NOT NULL,
    source      text        NOT NULL CHECK (source IN ('seed', 'user', 'approved_rewrite')),
    approval_id bigint,
    created_by  text        NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (query_key, version)
);

CREATE TABLE qp.approvals (
    id             bigserial   PRIMARY KEY,
    run_id         text        NOT NULL,
    token_hmac     text        NOT NULL UNIQUE,      -- HMAC-SHA256 of the token; the raw token is never stored
    change_kind    text        NOT NULL CHECK (change_kind IN ('create_index', 'rewrite', 'index_and_rewrite')),
    change_sql     text        NOT NULL,
    sql_sha256     text        NOT NULL,
    target_db      text        NOT NULL,
    schema_sha256  text        NOT NULL,
    query_key      text        NOT NULL,
    base_version   int         NOT NULL,
    summary        jsonb       NOT NULL DEFAULT '{}'::jsonb,
    status         text        NOT NULL DEFAULT 'pending'
                               CHECK (status IN ('pending', 'applied', 'rejected', 'refused', 'expired')),
    created_at     timestamptz NOT NULL DEFAULT now(),
    expires_at     timestamptz NOT NULL DEFAULT now() + interval '24 hours',
    decided_at     timestamptz,
    decided_by     text,
    used_at        timestamptz,
    applied_object text
);

ALTER TABLE qp.saved_queries
    ADD CONSTRAINT saved_queries_approval_fk FOREIGN KEY (approval_id) REFERENCES qp.approvals(id);

-- Every attempt to use an approval (including refused retries) is logged.
CREATE TABLE qp.approval_attempts (
    id          bigserial   PRIMARY KEY,
    approval_id bigint,
    outcome     text        NOT NULL,
    reason      text        NOT NULL,
    attempted_at timestamptz NOT NULL DEFAULT now()
);

-- Demo saved queries (version 1). LIMIT queries end ORDER BY with a unique tie-breaker (id).
INSERT INTO qp.saved_queries (query_key, version, title, sql_text, sql_sha256, source, created_by) VALUES
('customer-recent-completed', 1, 'Recent completed orders for one customer',
$q$SELECT id, created_at, total
FROM orders
WHERE customer_id = 4821 AND status = 'completed'
ORDER BY created_at DESC, id DESC
LIMIT 50$q$, '', 'seed', 'seed'),
('orders-on-day', 1, 'All orders placed on one local calendar day',
$q$SELECT id, customer_id, total
FROM orders
WHERE DATE(created_at) = DATE '2026-03-08'
ORDER BY id$q$, '', 'seed', 'seed'),
-- Prefix LIKE under en_US.utf8: a plain B-tree on email is not usable for LIKE 'x%' (needs text_pattern_ops),
-- so a first attempt with a plain index genuinely fails the sandbox speedup check.
('customers-email-prefix', 1, 'Customers whose email starts with a prefix',
$q$SELECT id, name, region
FROM customers
WHERE email LIKE 'shared31%'
ORDER BY id$q$, '', 'seed', 'seed');

UPDATE qp.saved_queries SET sql_sha256 = encode(sha256(convert_to(sql_text, 'UTF8')), 'hex');
