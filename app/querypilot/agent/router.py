"""Hybrid cloud-local inference routing: decides, for every LLM call, cloud (NVIDIA NIM) or local (Ollama).

Rules, enforced in code in this order (policy values in app/config/routing.json):
1. Sensitivity. A run is local-only when its SQL compares a personal-data column with a literal (for example
   `email LIKE 'shared31%'`: the value would leave the machine in the prompt) or when the user ticked "keep this run
   on this machine". A local-only run never calls the cloud: if the local model is down the run stops (fail closed);
   the LLM client re-checks this before every cloud request.
2. Availability and cost. Local model unreachable -> cloud. Cloud failing repeatedly (circuit open) or today's cloud
   token budget used up -> local.
3. Task shape and size. Short steps (choosing doc searches, grading retrieved evidence) -> local. Planning the fix and
   diagnosing a failed attempt -> the larger cloud model. A prompt too long for the local context -> cloud.
4. Fallback during a call (agent/llm.py): a failed cloud request (rate limit, network, 5xx) is retried locally; a
   failed or invalid local reply is escalated to the cloud, except in a local-only run.
Every decision and its reason are stored with the call (llm_usage.provider / route_reason) and shown in the trace.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from functools import lru_cache

import httpx
from pglast import ast

from ..config import ROUTING_FILE, get_settings
from ..guardrails.validator import _col, parse_one, walk

CLOUD, LOCAL, HYBRID = "cloud", "local", "hybrid"   # providers are cloud/local; modes add hybrid


@dataclass(frozen=True)
class Route:
    provider: str          # cloud | local
    reason: str
    rule: str              # sensitivity | availability | budget | task_shape | size | mode


@lru_cache
def policy() -> dict:
    return json.loads(ROUTING_FILE.read_text())


# ------------------------------------------------------------------ rule 1: sensitivity
def personal_data_literals(sql: str, columns: list[str] | None = None) -> list[str]:
    """Comparisons in the query that put a literal next to a personal-data column ('customers.email' style names).

    Resolves aliases through every RangeVar in the statement (subqueries and CTEs included). An unqualified column
    counts if any table in the query has a personal-data column of that name (conservative)."""
    classified = [c.lower().split(".", 1) for c in (columns if columns is not None else policy()["personal_data_columns"])]
    try:
        stmt = parse_one(sql)
    except ValueError:
        return []
    alias: dict[str, str] = {}
    for n in walk(stmt):
        if isinstance(n, ast.RangeVar):
            alias[(n.alias.aliasname if n.alias else n.relname).lower()] = n.relname.lower()
    tables = set(alias.values())
    hits: list[str] = []
    for n in walk(stmt):
        if not isinstance(n, ast.A_Expr):
            continue
        inner = list(walk([n.lexpr, n.rexpr]))
        if not any(isinstance(x, ast.A_Const) and not x.isnull for x in inner):
            continue
        for c in (_col(x) for x in inner):
            if not c:
                continue
            qual, col = c
            owners = {alias.get(qual, qual)} if qual else tables
            for t, cc in classified:
                if cc == col and t in owners and f"{t}.{col}" not in hits:
                    hits.append(f"{t}.{col}")
    return hits


def run_routing(sql: str, local_only_requested: bool = False) -> dict:
    """Per-run routing facts, decided once in validate_input and kept in the checkpointed state."""
    mode = get_settings().llm_routing
    pii = personal_data_literals(sql)
    reasons = []
    if mode == LOCAL:
        reasons.append("routing mode is local")
    if local_only_requested:
        reasons.append("the user asked to keep this run on this machine")
    if pii:
        reasons.append(f"the query compares personal data ({', '.join(pii)}) with a literal value")
    # Mode "cloud" means routing is switched off for this deployment (no local model): nothing is enforced, and the
    # API refuses an explicit keep-local request instead of silently ignoring it.
    return {"mode": mode, "local_only": mode != CLOUD and bool(reasons), "reasons": reasons, "personal_data": pii}


# ------------------------------------------------------------------ rule 2: availability and cost
_lock = threading.Lock()
_local_seen: dict = {"t": 0.0, "ok": False, "detail": ""}
_cloud_failures: list[float] = []
_circuit_until = [0.0]
_cloud_tokens: dict = {"t": 0.0, "day": "", "used": 0}


def local_status(force: bool = False) -> tuple[bool, str]:
    """Is the local model served? Cached for local_health_cache_seconds."""
    s, ttl = get_settings(), policy()["local_health_cache_seconds"]
    with _lock:
        if not force and time.monotonic() - _local_seen["t"] < ttl:
            return _local_seen["ok"], _local_seen["detail"]
    ok, detail = False, ""
    try:
        r = httpx.get(f"{s.ollama_url}/api/tags", timeout=3)
        names = {m.get("name") for m in r.json().get("models", [])}
        ok = s.local_model in names or f"{s.local_model}:latest" in names
        detail = f"{s.local_model} served by Ollama" if ok else f"{s.local_model} is not pulled in Ollama"
    except Exception as e:                       # noqa: BLE001
        detail = f"Ollama unreachable at {s.ollama_url}: {type(e).__name__}"
    with _lock:
        _local_seen.update(t=time.monotonic(), ok=ok, detail=detail)
    return ok, detail


def note_cloud_result(ok: bool) -> None:
    """Circuit breaker: N cloud failures within the open window send traffic local for circuit_open_seconds."""
    p, now = policy(), time.monotonic()
    with _lock:
        if ok:
            _cloud_failures.clear()
            return
        _cloud_failures.append(now)
        _cloud_failures[:] = [t for t in _cloud_failures if now - t < p["circuit_open_seconds"]]
        if len(_cloud_failures) >= p["cloud_failures_to_open_circuit"]:
            _circuit_until[0] = now + p["circuit_open_seconds"]


def circuit_open() -> float:
    """Seconds until the cloud circuit closes again (0 = closed)."""
    with _lock:
        return max(0.0, _circuit_until[0] - time.monotonic())


def cloud_tokens_today() -> int:
    from ..memory import store                    # local import: store imports nothing from here
    day = time.strftime("%Y-%m-%d")
    with _lock:
        if _cloud_tokens["day"] == day and time.monotonic() - _cloud_tokens["t"] < 60:
            return _cloud_tokens["used"]
    used = store.cloud_tokens_since_midnight()
    with _lock:
        _cloud_tokens.update(t=time.monotonic(), day=day, used=used)
    return used


def reset_state() -> None:
    """Tests only."""
    with _lock:
        _local_seen.update(t=0.0, ok=False, detail="")
        _cloud_failures.clear()
        _circuit_until[0] = 0.0
        _cloud_tokens.update(t=0.0, day="", used=0)


# ------------------------------------------------------------------ the decision
def estimate_tokens(text: str) -> int:
    return len(text) // 3          # conservative for SQL/JSON-heavy prompts (≈3-4 chars per token)


def decide(step: str, prompt_tokens: int, routing: dict | None) -> Route:
    s, p = get_settings(), policy()
    routing = routing or {}
    mode = s.llm_routing
    if mode == CLOUD:
        return Route(CLOUD, "routing mode is cloud", "mode")
    local_ok, local_detail = local_status()
    if routing.get("local_only") or mode == LOCAL:
        why = "; ".join(routing.get("reasons") or ["routing mode is local"])
        if not local_ok:
            raise LocalOnlyUnavailable(f"this run must stay on this machine ({why}), but the local model is not "
                                       f"available: {local_detail}")
        return Route(LOCAL, f"local only: {why}", "sensitivity")
    if not local_ok:
        return Route(CLOUD, f"local model unavailable ({local_detail})", "availability")
    if (wait := circuit_open()) > 0:
        return Route(LOCAL, f"cloud failing: circuit open for {wait:.0f} s more", "availability")
    if cloud_tokens_today() >= p["cloud_tokens_per_day"]:
        return Route(LOCAL, f"cloud token budget for today ({p['cloud_tokens_per_day']:,}) used up", "budget")
    if step in p["local_steps"]:
        if prompt_tokens > p["max_local_prompt_tokens"]:
            return Route(CLOUD, f"prompt ≈{prompt_tokens:,} tokens is too long for the local context", "size")
        return Route(LOCAL, f"short {step} step: the local model is enough", "task_shape")
    return Route(CLOUD, f"{step} step needs the larger cloud model", "task_shape")


class LocalOnlyUnavailable(RuntimeError):
    """A local-only run cannot proceed: the cloud is never used as a fallback for it."""
