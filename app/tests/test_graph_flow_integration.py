"""Graph wiring test with a scripted stub LLM (no network). Uses the REAL validator, inspector,
sandbox, approval service, checkpointer and memory. The stub's first candidate is a real mistake
(index without the rewrite), so the sandbox genuinely fails it; the second candidate passes.
The reviewer rejects, so the target is never changed by this test.
It runs in its own memory namespace and removes everything it wrote, so the scripted run and its
lesson never appear in the demo's run history or recall.
"""
import os
import re

import psycopg
import pytest

from querypilot.agent import graph as G
from querypilot.agent import runner
from querypilot.agent.schemas import Candidate, Grade, GradedItem, Reflection, ResearchPlan
from querypilot.approval import service
from querypilot.config import get_settings
from querypilot.db import connect
from querypilot.memory import store
from querypilot.rag import retriever

pytestmark = pytest.mark.integration

TEST_NS = "test-pytest"


def _cleanup_namespace() -> None:
    with connect("memory") as conn:
        ids = [r[0] for r in conn.execute("SELECT run_id FROM runs WHERE config->>'namespace' = %s", (TEST_NS,))]
        for sql in ("DELETE FROM run_events WHERE run_id = ANY(%s)", "DELETE FROM llm_usage WHERE run_id = ANY(%s)",
                    "DELETE FROM checkpoint_writes WHERE thread_id = ANY(%s)",
                    "DELETE FROM checkpoint_blobs WHERE thread_id = ANY(%s)",
                    "DELETE FROM checkpoints WHERE thread_id = ANY(%s)", "DELETE FROM runs WHERE run_id = ANY(%s)"):
            conn.execute(sql, (ids,))
        conn.execute("DELETE FROM tuning_outcomes WHERE namespace = %s", (TEST_NS,))
    if ids:
        s = get_settings()
        with psycopg.connect(f"host={s.target_host} port={s.target_port} dbname=orders_demo user=qp_admin "
                             f"password={os.environ['TARGET_ADMIN_PASSWORD']}", autocommit=True) as a:
            a.execute("DELETE FROM qp.approval_attempts WHERE approval_id IN "
                      "(SELECT id FROM qp.approvals WHERE run_id = ANY(%s))", (ids,))
            a.execute("DELETE FROM qp.approvals WHERE run_id = ANY(%s)", (ids,))


@pytest.fixture
def isolated_memory():
    previous = os.environ.get("QP_MEMORY_NAMESPACE")
    os.environ["QP_MEMORY_NAMESPACE"] = TEST_NS
    get_settings.cache_clear()
    try:
        yield
    finally:
        _cleanup_namespace()
        if previous is None:
            os.environ.pop("QP_MEMORY_NAMESPACE", None)
        else:
            os.environ["QP_MEMORY_NAMESPACE"] = previous
        get_settings.cache_clear()

RANGE = ("SELECT id, customer_id, total\nFROM orders\nWHERE created_at >= DATE '2026-03-08' "
         "AND created_at < DATE '2026-03-09'\nORDER BY id")


class FakeLLM:
    script = []

    def __init__(self, run_id, model=None, budget=None, routing=None):
        self.calls = 0
        self.last_route = {}

    def structured(self, node, system, user, schema, **kw):
        self.calls += 1
        want, value = FakeLLM.script.pop(0)
        assert want is schema, (node, want, schema)
        return value(user) if callable(value) else value


def test_fail_reflect_pass_interrupt_reject(monkeypatch, isolated_memory):
    assert get_settings().memory_namespace == TEST_NS
    store.migrate()
    retriever.load_snapshot(18)
    FakeLLM.script = [
        (ResearchPlan, ResearchPlan(diagnosis="DATE() on created_at forces a sequential scan",
                                    search_queries=["index on expression date function"],
                                    catalog_facts=["catalog:orders:indexes"])),
        (Grade, lambda user: Grade(items=[GradedItem(id="catalog:orders:indexes", relevance=2, why="existing indexes")]
                                   + [GradedItem(id=i, relevance=2, why="docs on expression indexes")
                                      for i in re.findall(r"\[(pg18:[^\]]+)\]", user)[:1]],
                                   sufficient=True)),
        (Candidate, Candidate(hypothesis="index on created_at", indexes=["CREATE INDEX qp_t_created ON orders (created_at)"],
                              expected={"uses_index": "qp_t_created", "plan_node": "Index Scan", "min_speedup": 10},
                              citations=[{"id": "catalog:orders:indexes", "claim": "orders has only the orders_pkey index"}])),
        (Reflection, Reflection(mismatch="planner ignored the index because DATE() wraps the column",
                                lesson="DATE(created_at) needs the range rewrite before an index helps",
                                search_queries=[])),
        (Candidate, Candidate(hypothesis="half-open range + index", indexes=["CREATE INDEX qp_t_created ON orders (created_at)"],
                              rewrite={"kind": "date_range", "sql": RANGE},
                              expected={"uses_index": "qp_t_created", "plan_node": "Index Scan", "min_speedup": 10})),
    ]
    monkeypatch.setattr(G, "LLM", FakeLLM)
    run_id = runner.start_run("orders-on-day", 1, background=False)
    st = runner.state(run_id)
    assert runner.waiting_for_approval(run_id), st.get("error")
    assert [a["passed"] for a in st["attempts"]] == [False, True]
    assert st["attempts"][0]["failed_checks"] == ["speedup", "plan_uses_change"]   # the plan ignores the index
    assert st["attempts"][0]["expectation_check"]["index_used"] is False
    aid = st["approval_id"]
    token = service.issue_token(aid)
    runner.resume(run_id, {"action": "reject", "token": token, "reviewer": "pytest"})
    run = store.get_run(run_id)
    assert run["status"] == "rejected", run["summary"]
    kinds = [e["kind"] for e in store.events_since(run_id)]
    assert "fail" in kinds and "pass" in kinds and "approval" in kinds and kinds[-1] == "done"
    lessons = [h["lesson"] for h in store.recall({"orders": "x"}) if h["run_id"] == run_id]
    assert any("range rewrite" in l for l in lessons)
    assert service.apply(aid, token, "pytest").status == "refused"     # replay after reject


def test_already_fast_query_stops_before_any_llm_call(monkeypatch, isolated_memory):
    """With the skip floor above the query's target time, the run ends after inspect: no LLM call, no sandbox trial,
    nothing remembered. (Floor raised to 1e9 ms so the real 'orders-on-day' query counts as already fast.)"""
    store.migrate()
    os.environ["QP_SKIP_BELOW_MS"] = "1000000000"
    get_settings.cache_clear()
    try:
        FakeLLM.script = []                      # any LLM call would pop from an empty list and fail the run
        monkeypatch.setattr(G, "LLM", FakeLLM)
        run_id = runner.start_run("orders-on-day", 1, background=False)
        st = runner.state(run_id)
        assert st["status"] == "already_fast", st.get("error")
        assert not st.get("attempts") and not runner.waiting_for_approval(run_id)
        assert store.get_run(run_id)["status"] == "already_fast"
        titles = [e["title"] for e in store.events_since(run_id)]
        assert any(t.startswith("Already fast:") for t in titles)
        assert store.run_usage(run_id)["calls"] == 0
        assert not [h for h in store.recall({"orders": "x"}) if h["run_id"] == run_id]
    finally:
        os.environ.pop("QP_SKIP_BELOW_MS", None)
        get_settings.cache_clear()
