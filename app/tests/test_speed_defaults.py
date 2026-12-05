"""App speed defaults: 2 attempts, and a query already under 2 ms on the target is not tuned.
The evaluation harness keeps its own protocol (3 attempts, no skip): see evals/harness.py."""
from querypilot.agent import graph as G
from querypilot.config import get_settings


def test_app_defaults(monkeypatch):
    monkeypatch.delenv("QP_MAX_ATTEMPTS", raising=False)
    monkeypatch.delenv("QP_SKIP_BELOW_MS", raising=False)
    get_settings.cache_clear()
    try:
        s = get_settings()
        assert s.max_attempts == 2 and s.skip_below_ms == 2.0
    finally:
        get_settings.cache_clear()


def test_route_after_inspect():
    assert G._route_after_inspect({"status": "running"}) == "recall"
    assert G._route_after_inspect({"status": "already_fast"}) == "finish"
    assert G._route_after_inspect({"status": "error", "error": "boom"}) == "finish"
