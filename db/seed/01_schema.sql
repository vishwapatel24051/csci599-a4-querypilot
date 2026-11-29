-- Demo "orders" schema shared by the target database and the sandbox template.
-- Runs as the table owner (executor on the target, sandbox_runner on the sandbox).
-- Only primary keys exist up front: the missing secondary indexes are what the agent has to find.

CREATE TABLE customers (
    id          bigint      PRIMARY KEY,
    email       text        NOT NULL,          -- NOT unique on purpose (duplicate emails = hard case)
    name        text        NOT NULL,
    region      text        NOT NULL,
    referred_by bigint,                        -- nullable on purpose (NOT IN hard case)
    created_at  timestamptz NOT NULL
);

CREATE TABLE products (
    id           bigint        PRIMARY KEY,
    sku          text          NOT NULL UNIQUE,
    name         text          NOT NULL,
    category     text          NOT NULL,
    price        numeric(10,2) NOT NULL,
    discontinued boolean       NOT NULL
);

CREATE TABLE orders (
    id          bigint        PRIMARY KEY,
    customer_id bigint,                        -- NULL = guest checkout (hard case)
    status      text          NOT NULL,
    total       numeric(12,2) NOT NULL,
    created_at  timestamptz   NOT NULL,
    ship_region text          NOT NULL,
    coupon_code text
);

CREATE TABLE order_items (
    order_id   bigint        NOT NULL,
    line_no    int           NOT NULL,
    product_id bigint        NOT NULL,
    quantity   int           NOT NULL,
    unit_price numeric(10,2) NOT NULL,
    PRIMARY KEY (order_id, line_no)
);
