"""Integration test (needs `docker compose up -d target sandbox memory`): bound single-use approvals.

Applies a small index on products through the real executor, proves a replay is refused and a
forged token is refused, then drops the index again as the admin role (cleanup only).
"""
import os

import psycopg
import pytest

from querypilot.approval import service
from querypilot.config import get_settings
from querypilot.db import connect
from querypilot.tools.inspector import load_catalog

pytestmark = pytest.mark.integration


def _admin():
    s = get_settings()
    return psycopg.connect(f"host={s.target_host} port={s.target_port} dbname=orders_demo user=qp_admin "
                           f"password={os.environ['TARGET_ADMIN_PASSWORD']}", autocommit=True)


@pytest.fixture
def fresh_catalog():
    with connect("agent_ro") as conn:
        cat, _ = load_catalog(conn)
    return cat


def test_apply_once_then_refuse(fresh_catalog):
    ddl = "CREATE INDEX qp_test_products_category ON products (category)"
    change = {"indexes": [ddl], "rewrite": None}
    aid = service.create_approval("test-run", "customer-recent-completed", 1, change,
                                  fresh_catalog.schema_hash(), {"note": "integration test"})
    try:
        assert service.apply(aid, "forged-token", "tester").status == "refused"
        token = service.issue_token(aid)
        first = service.apply(aid, token, "tester")
        assert first.status == "applied", first.reason
        assert first.applied == ["qp_test_products_category"]
        again = service.apply(aid, token, "tester")
        assert again.status == "refused" and "already used" in again.reason
        rec = service.get_approval(aid)
        assert [a["outcome"] for a in rec["attempts"]] == ["refused", "applied", "refused"]
        with connect("agent_ro") as conn:
            cat, _ = load_catalog(conn)
        assert "qp_test_products_category" in cat.tables["products"].indexes
    finally:
        with _admin() as a:
            a.execute("DROP INDEX IF EXISTS qp_test_products_category")
            a.execute("DELETE FROM qp.approval_attempts WHERE approval_id = %s", (aid,))
            a.execute("DELETE FROM qp.approvals WHERE id = %s", (aid,))


def test_schema_change_invalidates_approval(fresh_catalog):
    change = {"indexes": ["CREATE INDEX qp_test_products_price ON products (price)"], "rewrite": None}
    aid = service.create_approval("test-run-2", "customer-recent-completed", 1, change,
                                  fresh_catalog.schema_hash(), {})
    token = service.issue_token(aid)
    with _admin() as a:
        a.execute("CREATE INDEX qp_test_products_sku2 ON products (sku, name)")
    try:
        d = service.apply(aid, token, "tester")
        assert d.status == "refused" and "schema hash mismatch" in d.reason
    finally:
        with _admin() as a:
            a.execute("DROP INDEX IF EXISTS qp_test_products_sku2")
            a.execute("DROP INDEX IF EXISTS qp_test_products_price")
            a.execute("DELETE FROM qp.approval_attempts WHERE approval_id = %s", (aid,))
            a.execute("DELETE FROM qp.approvals WHERE id = %s", (aid,))
