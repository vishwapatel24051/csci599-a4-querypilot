"""Hybrid cloud-local routing: the routing rules, the sensitivity guard and the fallbacks (no network, no database)."""
import dataclasses

import pytest

from querypilot import config
from querypilot.agent import llm as llm_mod
from querypilot.agent import router
from querypilot.agent.schemas import Grade


@pytest.fixture
def settings(monkeypatch):
    def use(mode="hybrid", key="test-key"):
        s = dataclasses.replace(config.get_settings(), llm_routing=mode, nvidia_api_key=key, nim_model="cloud-model",
                                local_model="local-model")
        monkeypatch.setattr(router, "get_settings", lambda: s)
        monkeypatch.setattr(llm_mod, "get_settings", lambda: s)
        return s
    router.reset_state()
    monkeypatch.setattr(router, "cloud_tokens_today", lambda: 0)
    monkeypatch.setattr(router, "local_status", lambda force=False: (True, "local-model served by Ollama"))
    yield use
    router.reset_state()


# ------------------------------------------------------------------ rule 1: sensitivity
@pytest.mark.parametrize("sql, expected", [
    ("SELECT id FROM customers WHERE lower(email) LIKE 'shared31%' ORDER BY id", ["customers.email"]),
    ("SELECT c.id FROM customers c JOIN orders o ON o.customer_id = c.id WHERE c.name = 'Ann' ORDER BY c.id",
     ["customers.name"]),
    ("SELECT id FROM orders WHERE customer_id IN (SELECT id FROM customers WHERE email IN ('a@x.com')) ORDER BY id",
     ["customers.email"]),
    ("SELECT id FROM orders WHERE customer_id = 4821 AND status = 'completed' ORDER BY id", []),   # not classified
    ("SELECT id, email, name FROM customers WHERE region = 'west' ORDER BY id", []),               # selected, no literal
    ("SELECT id FROM customers WHERE email IS NULL ORDER BY id", []),                              # no value
    ("SELECT p.id FROM products p WHERE p.name LIKE 'Desk%' ORDER BY p.id", []),                   # other table's name
])
def test_personal_data_literals(sql, expected):
    assert router.personal_data_literals(sql, ["customers.email", "customers.name"]) == expected


def test_run_routing_marks_local_only(settings):
    settings("hybrid")
    rt = router.run_routing("SELECT id FROM customers WHERE email LIKE 'shared31%' ORDER BY id")
    assert rt["local_only"] and "personal data (customers.email)" in rt["reasons"][0]
    assert router.run_routing("SELECT id FROM orders ORDER BY id", local_only_requested=True)["local_only"]
    assert not router.run_routing("SELECT id FROM orders ORDER BY id")["local_only"]


def test_cloud_mode_enforces_nothing(settings):
    settings("cloud")
    rt = router.run_routing("SELECT id FROM customers WHERE email LIKE 'shared31%' ORDER BY id")
    assert not rt["local_only"] and rt["personal_data"] == ["customers.email"]
    assert router.decide("grade", 100, rt).provider == "cloud"


# ------------------------------------------------------------------ rules 2 and 3
def test_task_shape(settings):
    settings("hybrid")
    assert router.decide("research", 2000, {}).provider == "local"
    assert router.decide("grade", 2000, {}).provider == "local"
    assert router.decide("plan", 2000, {}).provider == "cloud"
    assert router.decide("reflect", 2000, {}).provider == "cloud"


def test_long_prompt_goes_to_cloud(settings):
    settings("hybrid")
    r = router.decide("grade", router.policy()["max_local_prompt_tokens"] + 1, {})
    assert (r.provider, r.rule) == ("cloud", "size")


def test_local_only_never_cloud(settings):
    settings("hybrid")
    rt = {"local_only": True, "reasons": ["the query compares personal data (customers.email) with a literal value"]}
    assert router.decide("plan", 2000, rt).provider == "local"          # even the planning step


def test_local_only_fails_closed_when_local_down(settings, monkeypatch):
    settings("hybrid")
    monkeypatch.setattr(router, "local_status", lambda force=False: (False, "Ollama unreachable"))
    with pytest.raises(router.LocalOnlyUnavailable):
        router.decide("grade", 100, {"local_only": True, "reasons": ["x"]})
    assert router.decide("grade", 100, {}).provider == "cloud"            # a normal run just uses the cloud


def test_circuit_breaker_sends_steps_local(settings):
    settings("hybrid")
    for _ in range(router.policy()["cloud_failures_to_open_circuit"]):
        router.note_cloud_result(False)
    r = router.decide("plan", 2000, {})
    assert (r.provider, r.rule) == ("local", "availability")
    router.reset_state()
    assert router.decide("plan", 2000, {}).provider == "cloud"


def test_daily_cloud_budget(settings, monkeypatch):
    settings("hybrid")
    monkeypatch.setattr(router, "cloud_tokens_today", lambda: router.policy()["cloud_tokens_per_day"])
    r = router.decide("plan", 2000, {})
    assert (r.provider, r.rule) == ("local", "budget")


# ------------------------------------------------------------------ rule 4: fallbacks in the client
GOOD = '{"items": [], "sufficient": true, "missing": "", "next_queries": []}'
USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "latency_ms": 7}


def test_cloud_refuses_local_only_run(settings):
    settings("hybrid")
    c = llm_mod.LLM(None, routing={"local_only": True})
    with pytest.raises(llm_mod.LLMError, match="refused"):
        c._cloud_chat("plan", [{"role": "user", "content": "x"}], 10, 0.2, "test")
    assert c.calls == 0


def test_cloud_failure_falls_back_to_local(settings, monkeypatch):
    settings("hybrid")
    c = llm_mod.LLM(None)

    def down(*a, **k):
        raise llm_mod.ProviderDown("cloud unavailable after 2 attempts (RateLimitError)")
    monkeypatch.setattr(c, "_cloud_chat", down)
    monkeypatch.setattr(c, "_local_chat", lambda *a, **k: (GOOD, "stop", USAGE))
    out = c.structured("plan", "sys", "user", Grade)
    assert out.sufficient and c.last_route["provider"] == "local" and c.last_route["rule"] == "fallback"


def test_invalid_local_output_escalates_to_cloud(settings, monkeypatch):
    settings("hybrid")
    c = llm_mod.LLM(None)
    monkeypatch.setattr(c, "_local_chat", lambda *a, **k: ("not json", "stop", USAGE))
    monkeypatch.setattr(c, "_cloud_chat", lambda *a, **k: (GOOD, "stop", USAGE))
    c.structured("grade", "sys", "user", Grade)
    assert c.last_route["provider"] == "cloud" and c.last_route["reason"].startswith("escalated")


def test_local_only_run_is_never_escalated(settings, monkeypatch):
    settings("hybrid")
    c = llm_mod.LLM(None, routing={"local_only": True, "reasons": ["x"]})
    calls = []
    monkeypatch.setattr(c, "_local_chat", lambda *a, **k: ("not json", "stop", USAGE))
    monkeypatch.setattr(c, "_cloud_chat", lambda *a, **k: calls.append(1) or (GOOD, "stop", USAGE))
    with pytest.raises(llm_mod.LLMError, match="no fallback: this run is local-only"):
        c.structured("grade", "sys", "user", Grade)
    assert calls == []


def test_cloud_mode_has_no_fallback(settings, monkeypatch):
    settings("cloud")
    c = llm_mod.LLM(None)

    def down(*a, **k):
        raise llm_mod.ProviderDown("cloud unavailable")
    monkeypatch.setattr(c, "_cloud_chat", down)
    monkeypatch.setattr(c, "_local_chat", lambda *a, **k: (GOOD, "stop", USAGE))
    with pytest.raises(llm_mod.LLMError, match="no fallback"):
        c.structured("plan", "sys", "user", Grade)


# ------------------------------------------------------------------ constrained decoding for the local model
def test_local_index_pattern_accepts_real_statements_and_rejects_bare_names():
    import glob
    import json
    import re

    from querypilot.agent.schemas import INDEX_STATEMENT_PATTERN, Candidate, local_format
    pat = re.compile(INDEX_STATEMENT_PATTERN)
    seen = set()
    for f in glob.glob(str(config.ROOT / "evals" / "results" / "harness" / "*.json")):
        for rep in json.load(open(f))["repeats"]:
            for row in rep["rows"]:
                for s in (row.get("change") or {}).get("indexes", []):
                    seen.add(s.rstrip(";").strip())
    assert seen, "expected stored passing index statements"
    assert all(pat.match(s) for s in seen), [s for s in seen if not pat.match(s)]
    assert pat.match("CREATE INDEX qp_c ON customers (lower(email) text_pattern_ops)")
    assert pat.match("CREATE INDEX qp_o ON orders (created_at) WHERE status = 'refunded'")
    assert not pat.match("qp_idx_customers_lower_email")
    assert local_format(Candidate)["properties"]["indexes"]["items"]["pattern"] == INDEX_STATEMENT_PATTERN
    assert "pattern" not in json.dumps(Candidate.model_json_schema())          # the cloud schema is unchanged


def test_validator_explains_bare_index_name(catalog):
    from querypilot.guardrails.validator import validate_index
    v = validate_index("qp_idx_customers_lower_email", catalog)
    assert not v and "only an index name" in v.errors[0] and "parse error" in v.errors[0]


# ------------------------------------------------------------------ JSON extraction
def test_extract_json_takes_the_first_complete_object():
    from querypilot.agent.llm import _extract_json
    one = '{"items": [], "sufficient": true, "missing": "", "next_queries": []}'
    assert _extract_json(one) == one
    assert _extract_json(one + "\n" + one.replace("true", "false")) == one          # a second object after the first
    assert _extract_json("Here it is:\n```json\n" + one + "\n```") == one
    two = one.replace("true", "false")
    assert _extract_json("```json\n" + one + "\n" + two + "\n```") == one                  # two objects in one fence
    assert _extract_json("```json\n" + one + "\n```\n```json\n" + two + "\n```") == one   # two fenced objects
    assert _extract_json(one + "\n```json\n" + two + "\n```") == one                       # fenced second object
    assert _extract_json('Plan {draft}:\n```json\n' + one + "\n```") == one                 # a brace in prose first
    assert _extract_json('{"a": "x}"} trailing') == '{"a": "x}"}'                   # a brace inside a string
    cut = '{"items": [], "sufficient": tr'
    assert _extract_json(cut) == cut                                                # incomplete: left to the schema check


def test_second_object_no_longer_fails_the_call(settings, monkeypatch):
    settings("local")
    c = llm_mod.LLM(None)
    monkeypatch.setattr(c, "_local_chat", lambda *a, **k: (GOOD + "\n" + GOOD, "length", USAGE))
    assert c.structured("grade", "sys", "user", Grade).sufficient
