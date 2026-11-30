import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from querypilot.catalog import Catalog, Column, Table  # noqa: E402

TZ = "timestamp with time zone"


@pytest.fixture
def catalog() -> Catalog:
    """Mirror of the seeded demo schema (db/seed/01_schema.sql)."""
    # n_distinct values are the real pg_stats of the seeded database (categories: status, regions, category, ...).
    nd = {"customers": {"id": -1, "email": -0.9755, "name": -1, "region": 5, "referred_by": -0.4034, "created_at": -0.9975},
          "products": {"id": -1, "sku": -1, "name": -1, "category": 20, "price": -0.8487, "discontinued": 2},
          "orders": {"id": -1, "customer_id": 110723, "status": 5, "total": 49482, "created_at": -0.9496,
                     "ship_region": 5, "coupon_code": 150},
          "order_items": {"order_id": -0.3269, "line_no": 3, "product_id": 9990, "quantity": 5, "unit_price": 29814}}

    def t(name, cols, keys, indexes=None):
        return Table(name, {c[0]: Column(c[0], c[1], c[2], nd[name].get(c[0])) for c in cols}, keys, indexes or {})
    return Catalog(tables={
        "customers": t("customers", [("id", "bigint", True), ("email", "text", True), ("name", "text", True),
                                     ("region", "text", True), ("referred_by", "bigint", False),
                                     ("created_at", TZ, True)], [("id",)],
                       {"customers_pkey": "CREATE UNIQUE INDEX customers_pkey ON public.customers USING btree (id)"}),
        "products": t("products", [("id", "bigint", True), ("sku", "text", True), ("name", "text", True),
                                   ("category", "text", True), ("price", "numeric(10,2)", True),
                                   ("discontinued", "boolean", True)], [("id",), ("sku",)]),
        "orders": t("orders", [("id", "bigint", True), ("customer_id", "bigint", False), ("status", "text", True),
                               ("total", "numeric(12,2)", True), ("created_at", TZ, True),
                               ("ship_region", "text", True), ("coupon_code", "text", False)], [("id",)],
                    {"orders_pkey": "CREATE UNIQUE INDEX orders_pkey ON public.orders USING btree (id)"}),
        "order_items": t("order_items", [("order_id", "bigint", True), ("line_no", "integer", True),
                                         ("product_id", "bigint", True), ("quantity", "integer", True),
                                         ("unit_price", "numeric(10,2)", True)], [("order_id", "line_no")]),
    })
