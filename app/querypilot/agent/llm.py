"""LLM client: cloud (NVIDIA NIM developer endpoint, OpenAI-compatible, free tier) and local (Ollama), chosen per call
by agent/router.py (hybrid cloud-local routing).

Guardrails enforced here (code, not prompt):
* a local-only run (personal data in the query, or the user asked) never reaches the cloud client: _cloud_chat
  refuses it, and no fallback goes to the cloud for it;
* process-wide rate limit for the cloud (QP_LLM_RPM, default 30/min, under NIM's ~40/min cap), backoff on 429/5xx;
* per-run call budget (QP_LLM_CALLS_PER_RUN) -> BudgetExceeded stops a runaway loop;
* structured output: every reply must parse into a pydantic model, else one repair retry, else error. Local calls
  also use Ollama's schema-constrained decoding (`format` = the JSON schema);
* every call's provider, route reason, tokens and latency go to llm_usage (cost analysis) and the run's trace.
"""
from __future__ import annotations

import json
import re
import threading
import time
from typing import TypeVar

import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI, RateLimitError
from pydantic import BaseModel, ValidationError

from ..config import get_settings
from ..memory import store
from . import router
from .router import CLOUD, LOCAL
from .schemas import local_format

T = TypeVar("T", bound=BaseModel)
_rate_lock = threading.Lock()
_last_call = [0.0]
_GRAPH_NODE = {"research": "retrieve"}          # LLM step name -> graph node shown in the trace


class BudgetExceeded(RuntimeError):
    pass


class LLMError(RuntimeError):
    pass


class ProviderDown(LLMError):
    """The provider did not answer (rate limit, network, timeout, 5xx, rejected request)."""


class InvalidOutput(LLMError):
    """The provider answered twice, but not in the required schema."""


def _throttle(rpm: int) -> None:
    gap = 60.0 / max(rpm, 1)
    with _rate_lock:
        wait = _last_call[0] + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.monotonic()


def _extract_json(text: str) -> str:
    """The FIRST complete JSON object of a reply. A model may wrap it in a markdown fence and may write a second
    object after it (seen with gemma4:e4b, with and without a fence), so parse one object instead of taking the
    span up to the last brace."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return text
    fence = re.search(r"```(?:json)?\s*(?=\{)", text)
    for at in sorted({start, fence.end() if fence else start}):
        try:
            _, stop = json.JSONDecoder().raw_decode(text, at)
            return text[at:stop]
        except ValueError:
            continue
    return text[start:end + 1]  # no complete object: hand the whole span to the schema check, which reports it


class LLM:
    def __init__(self, run_id: str | None, model: str | None = None, budget: int | None = None,
                 routing: dict | None = None):
        s = get_settings()
        self.routing = routing or {}
        self.mode = s.llm_routing
        self.model = model or s.nim_model                      # cloud model
        self.local_model = s.local_model
        self.client = (OpenAI(base_url=s.nim_base_url, api_key=s.nvidia_api_key, timeout=120, max_retries=0)
                       if s.nvidia_api_key and self.model else None)
        if self.client is None and self.mode == router.CLOUD:
            raise LLMError("NVIDIA_API_KEY / NIM_MODEL are not set (.env)")
        self.run_id = run_id
        self.rpm = s.llm_rpm
        self.json_mode = s.llm_json_mode
        self.budget = budget if budget is not None else s.llm_calls_per_run
        self.calls = 0
        self.last_route: dict = {}

    # ------------------------------------------------------------------ providers
    def _count_call(self) -> None:
        if self.calls >= self.budget:
            raise BudgetExceeded(f"LLM call budget of {self.budget} per run exhausted")
        self.calls += 1

    def _cloud_chat(self, node: str, messages: list[dict], max_tokens: int, temperature: float,
                    reason: str) -> tuple[str, str, dict]:
        if self.routing.get("local_only"):          # sensitivity guard: checked at the last point before the network
            raise LLMError(f"{node}: refused to send a local-only run to the cloud")
        if self.client is None:
            raise ProviderDown("cloud model not configured (NVIDIA_API_KEY / NIM_MODEL)")
        self._count_call()
        # With a local model to fall back to, give up on the cloud quickly instead of backing off for minutes.
        hybrid_fallback = self.mode == router.HYBRID and router.local_status()[0]
        tries, delay = (2, 2.0) if hybrid_fallback else (5, 4.0)
        last = ""
        for attempt in range(tries):
            _throttle(self.rpm)
            t0 = time.perf_counter()
            try:
                kw = {"response_format": {"type": "json_object"}} if self.json_mode else {}
                r = self.client.chat.completions.create(model=self.model, messages=messages, max_tokens=max_tokens,
                                                        temperature=temperature, top_p=0.95, **kw)
                ms = int((time.perf_counter() - t0) * 1000)
                u = r.usage
                usage = {"prompt_tokens": getattr(u, "prompt_tokens", None),
                         "completion_tokens": getattr(u, "completion_tokens", None), "latency_ms": ms}
                store.record_usage(self.run_id, node, self.model, usage["prompt_tokens"], usage["completion_tokens"],
                                   ms, True, provider=CLOUD, route_reason=reason)
                router.note_cloud_result(True)
                return r.choices[0].message.content or "", r.choices[0].finish_reason or "", usage
            except (RateLimitError, APIConnectionError, APITimeoutError) as e:
                last = f"{type(e).__name__}: {e}"
            except APIStatusError as e:
                last = f"HTTP {e.status_code}: {e}"
                if e.status_code < 500:
                    store.record_usage(self.run_id, node, self.model, None, None,
                                       int((time.perf_counter() - t0) * 1000), False, last, CLOUD, reason)
                    router.note_cloud_result(False)
                    raise ProviderDown(f"cloud request rejected ({last[:200]})") from None
            store.record_usage(self.run_id, node, self.model, None, None, int((time.perf_counter() - t0) * 1000),
                               False, last, CLOUD, reason)
            router.note_cloud_result(False)
            if attempt < tries - 1:
                time.sleep(delay)
                delay *= 2
        raise ProviderDown(f"cloud unavailable after {tries} attempts ({last[:160]})")

    def _local_chat(self, node: str, messages: list[dict], max_tokens: int, temperature: float, schema: dict,
                    reason: str) -> tuple[str, str, dict]:
        s = get_settings()
        self._count_call()
        t0 = time.perf_counter()
        body = {"model": self.local_model, "messages": messages, "stream": False, "think": False,
                "format": schema, "keep_alive": "30m",
                "options": {"temperature": temperature, "num_ctx": s.local_num_ctx, "num_predict": max_tokens}}
        try:
            r = httpx.post(f"{s.ollama_url}/api/chat", json=body, timeout=s.local_timeout_s)
            r.raise_for_status()
            d = r.json()
        except Exception as e:                                  # noqa: BLE001
            ms = int((time.perf_counter() - t0) * 1000)
            msg = f"{type(e).__name__}: {str(e)[:200]}"
            store.record_usage(self.run_id, node, self.local_model, None, None, ms, False, msg, LOCAL, reason)
            raise ProviderDown(f"local model failed ({msg})") from None
        ms = int((time.perf_counter() - t0) * 1000)
        usage = {"prompt_tokens": d.get("prompt_eval_count"), "completion_tokens": d.get("eval_count"), "latency_ms": ms}
        store.record_usage(self.run_id, node, self.local_model, usage["prompt_tokens"], usage["completion_tokens"],
                           ms, True, provider=LOCAL, route_reason=reason)
        return (d.get("message") or {}).get("content") or "", d.get("done_reason") or "", usage

    # ------------------------------------------------------------------ structured output on one provider
    def _attempt(self, provider: str, node: str, messages: list[dict], schema: type[T], max_tokens: int,
                 temperature: float, reason: str) -> tuple[T, dict]:
        shape = local_format(schema)                            # constrained decoding (local only)
        if provider == CLOUD:
            # Reasoning models spend hidden reasoning tokens from the same budget: give them room.
            budget = int(max_tokens * get_settings().llm_token_multiplier)
            chat = lambda m, n, b: self._cloud_chat(n, m, b, temperature, reason)   # noqa: E731
        else:
            budget = int(max_tokens * 1.5)                      # thinking is off locally
            chat = lambda m, n, b: self._local_chat(n, m, b, temperature, shape, reason)   # noqa: E731
        text, finish, usage = chat(messages, node, budget)
        try:
            return schema.model_validate_json(_extract_json(text)), usage
        except (ValidationError, ValueError) as e:
            if finish == "length" or not text.strip():
                problem = "Your previous reply was cut off or empty."
                budget = int(budget * 1.5)
            else:
                problem = f"Your previous reply did not match the schema: {str(e)[:800]}."
                messages = messages + [{"role": "assistant", "content": text[:4000]}]
            messages = messages + [{"role": "user", "content": problem + " Reply again with ONE complete JSON "
                                                                          "object only, as short as possible."}]
            text, _, usage2 = chat(messages, node + ":repair", budget)
            try:
                return schema.model_validate_json(_extract_json(text)), usage2
            except (ValidationError, ValueError) as e2:
                raise InvalidOutput(f"{node}: model output did not match the schema twice: {str(e2)[:300]}") from None

    def _fallback_allowed(self, to: str) -> tuple[bool, str]:
        if self.mode == router.CLOUD:
            return False, "routing mode is cloud (no fallback)"
        if to == CLOUD:
            if self.routing.get("local_only") or self.mode == router.LOCAL:
                return False, "this run is local-only"
            if self.client is None:
                return False, "no cloud model configured"
            return True, ""
        ok, detail = router.local_status()
        return ok, detail

    def structured(self, node: str, system: str, user: str, schema: type[T], max_tokens: int = 1800,
                   temperature: float = 0.2) -> T:
        shape = json.dumps(schema.model_json_schema(), separators=(",", ":"))
        messages = [
            {"role": "system", "content": system + "\n\nReply with ONE JSON object only, matching this JSON "
                                                   f"schema (no prose, no markdown):\n{shape}"},
            {"role": "user", "content": user},
        ]
        route = router.decide(node, router.estimate_tokens(messages[0]["content"] + user), self.routing)
        provider, reason, fallback_from = route.provider, route.reason, None
        try:
            out, usage = self._attempt(provider, node, messages, schema, max_tokens, temperature, reason)
        except (ProviderDown, InvalidOutput) as e:
            other = LOCAL if provider == CLOUD else CLOUD
            ok, why = self._fallback_allowed(other)
            if not ok:
                raise LLMError(f"{e} (no fallback: {why})") from None
            what = "invalid output" if isinstance(e, InvalidOutput) else "unavailable"
            fallback_from = {"provider": provider, "error": str(e)[:240]}
            reason = (f"escalated: local {what}" if other == CLOUD else f"fallback: cloud {what}") + f" ({str(e)[:120]})"
            provider = other
            out, usage = self._attempt(provider, node, messages, schema, max_tokens, temperature, reason)
        model = self.model if provider == CLOUD else self.local_model
        self.last_route = {"step": node, "provider": provider, "model": model, "reason": reason,
                           "rule": route.rule if fallback_from is None else "fallback", "fallback_from": fallback_from,
                           **usage}
        if self.run_id and self.mode != router.CLOUD:
            arrow = "local" if provider == LOCAL else "cloud"
            store.emit(self.run_id, _GRAPH_NODE.get(node, node), "route",
                       f"{node} → {arrow} ({model}) · {usage['latency_ms'] / 1000:.1f} s: {reason}"[:300],
                       self.last_route)
        return out
