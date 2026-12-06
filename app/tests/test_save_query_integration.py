"""Integration test (needs the Compose target DB): a saved query is planned by PostgreSQL (plain EXPLAIN, never run),
so mistakes the validator cannot see (it knows tables, not column names or types) are refused at save time.
Every case here is refused, so nothing is written to qp.saved_queries.
"""
import pytest

from querypilot.approval import service
from querypilot.db import connect
from querypilot.tools.inspector import load_catalog

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("sql, expect", [
    ("SELECT id, totl FROM orders WHERE customer_id = 5 ORDER BY id", ['column "totl" does not exist', "orders.total"]),
    ("SELECT id FROM orders WHERE created_at = 'last tuesday'", ["invalid input syntax for type timestamp"]),
    ("SELECT id FROM orders JOIN customers ON customers.id = orders.customer_id WHERE customers.id = 7",
     ['column reference "id" is ambiguous']),
    ("SELECT id FROM orders WHERE customer_id = 'abc'", ["invalid input syntax for type"]),
    ("SELECT id FROM orders WHERE lower(total) = 'x'", ["function lower(numeric) does not exist"]),
])
def test_planner_mistakes_are_refused_at_save(sql, expect):
    with pytest.raises(service.Refused) as e:
        service.save_user_query("pytest-never-saved", "never saved", sql, "pytest")
    msg = str(e.value)
    assert msg.startswith("PostgreSQL: ") and all(x in msg for x in expect), msg
    with connect("executor") as conn:          # agent_ro cannot read the qp schema at all
        n = conn.execute("SELECT count(*) FROM qp.saved_queries WHERE query_key = 'pytest-never-saved'").fetchone()[0]
    assert n == 0


def test_validator_still_runs_first():
    """Unsafe SQL never reaches the planner: the validator's reason comes back, not a PostgreSQL one."""
    with pytest.raises(service.Refused) as e:
        service.save_user_query("pytest-never-saved", "never saved", "DELETE FROM orders WHERE id = 1", "pytest")
    assert "only SELECT is allowed" in str(e.value)


def test_valid_query_passes_the_planner_check():
    with connect("agent_ro") as conn:
        catalog, _ = load_catalog(conn)
        service.check_with_planner(conn, "SELECT id, status, total FROM orders WHERE customer_id = 12345 ORDER BY id",
                                   catalog)
        # A runtime-only error is not visible to the planner: this one is saved and fails in the run instead.
        service.check_with_planner(conn, "SELECT id, total / 0 AS x FROM orders WHERE customer_id = 5 ORDER BY id",
                                   catalog)


def test_run_on_an_older_version_is_not_started():
    """The UI/API path (latest_only=True) refuses to start a run on a version that a newer one replaced: an approval
    for it would be refused at the end anyway. Raised before any run record or LLM call."""
    import os

    import psycopg

    from querypilot.agent import runner
    from querypilot.config import get_settings

    key = "pytest-versions"
    s = get_settings()
    admin = (f"host={s.target_host} port={s.target_port} dbname=orders_demo user=qp_admin "
             f"password={os.environ['TARGET_ADMIN_PASSWORD']}")
    try:
        service.save_user_query(key, "v1", "SELECT id, total FROM orders WHERE customer_id = 5 ORDER BY id", "pytest")
        service.save_user_query(key, "v2", "SELECT id, total FROM orders WHERE customer_id = 6 ORDER BY id", "pytest")
        with pytest.raises(runner.OlderVersion) as e:
            runner.start_run(key, 1, background=False, latest_only=True)
        assert "v2 (latest)" in str(e.value)
        assert not runner._active
    finally:
        with psycopg.connect(admin, autocommit=True) as a:
            a.execute("DELETE FROM qp.saved_queries WHERE query_key = %s", (key,))
