"""Unit tests for the sandbox's plan_uses_change check (no database needed)."""
from querypilot.tools.sandbox import plan_uses_change


def test_index_only_candidate_whose_index_is_unused_fails():
    # Same Seq Scan as the baseline: any speedup is cache warmth (observed on GCE: 2.95x with an unused index).
    ok, detail = plan_uses_change(["qp_customers_email"], [{"type": "Sort"}, {"type": "Seq Scan"}], has_rewrite=False)
    assert not ok and "qp_customers_email" in detail and "caching" in detail


def test_index_only_candidate_whose_index_is_used_passes():
    nodes = [{"type": "Sort"}, {"type": "Index Scan", "index": "qp_customers_email_pat"}]
    ok, detail = plan_uses_change(["qp_customers_email_pat"], nodes, has_rewrite=False)
    assert ok and "qp_customers_email_pat" in detail


def test_one_of_two_indexes_used_is_enough_and_names_are_case_insensitive():
    nodes = [{"type": "Index Only Scan", "index": "QP_A"}]
    assert plan_uses_change(["qp_a", "qp_b"], nodes, has_rewrite=False)[0]


def test_rewrite_counts_as_a_plan_change():
    assert plan_uses_change([], [{"type": "Seq Scan"}], has_rewrite=True)[0]
    assert plan_uses_change(["qp_unused"], [{"type": "Seq Scan"}], has_rewrite=True)[0]
