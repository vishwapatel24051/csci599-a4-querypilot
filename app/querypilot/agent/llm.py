"""LLM client for the NVIDIA NIM developer endpoint (OpenAI-compatible API, free tier).

Guardrails enforced here (code, not prompt):
* process-wide rate limit (QP_LLM_RPM, default 30/min, under NIM's ~40/min cap) with backoff on 429/5xx;
* per-run call budget (QP_LLM_CALLS_PER_RUN) -> BudgetExceeded stops a runaway loop;
* structured output: every reply must parse into a pydantic model, else one repair retry, else error;
* every call's tokens and latency go to llm_usage (cost analysis).
"""
from __future__ import annotations

import json
import re
import threading
import time
from typing import TypeVar

from openai import APIConnectionError, APIStatusError, OpenAI, RateLimitError
from pydantic import BaseModel, ValidationError

from ..config import get_settings
from ..memory import store

T = TypeVar("T", bound=BaseModel)
_rate_lock = threading.Lock()
_last_call = [0.0]


class BudgetExceeded(RuntimeError):
    pass


class LLMError(RuntimeError):
    pass


def _throttle(rpm: int) -> None:
    gap = 60.0 / max(rpm, 1)
    with _rate_lock:
        wait = _last_call[0] + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.monotonic()


def _extract_json(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.S)
    if fence:
        return fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if start != -1 and end > start else text


class LLM:
    def __init__(self, run_id: str | None, model: str | None = None, budget: int | None = None):
        s = get_settings()
        if not s.nvidia_api_key:
            raise LLMError("NVIDIA_API_KEY is not set (.env)")
        self.model = model or s.nim_model
        if not self.model:
            raise LLMError("NIM_MODEL is not set (.env)")
        self.client = OpenAI(base_url=s.nim_base_url, api_key=s.nvidia_api_key, timeout=120, max_retries=0)
        self.run_id = run_id
        self.rpm = s.llm_rpm
        self.json_mode = s.llm_json_mode
        self.budget = budget if budget is not None else s.llm_calls_per_run
        self.calls = 0

    def _chat(self, node: str, messages: list[dict], max_tokens: int, temperature: float) -> tuple[str, str]:
        if self.calls >= self.budget:
            raise BudgetExceeded(f"LLM call budget of {self.budget} per run exhausted")
        self.calls += 1
        delay = 4.0
        for attempt in range(5):
            _throttle(self.rpm)
            t0 = time.perf_counter()
            try:
                kw = {"response_format": {"type": "json_object"}} if self.json_mode else {}
                r = self.client.chat.completions.create(model=self.model, messages=messages, max_tokens=max_tokens,
                                                        temperature=temperature, top_p=0.95, **kw)
                ms = int((time.perf_counter() - t0) * 1000)
                u = r.usage
                store.record_usage(self.run_id, node, self.model, getattr(u, "prompt_tokens", None),
                                   getattr(u, "completion_tokens", None), ms, True)
                return r.choices[0].message.content or "", r.choices[0].finish_reason or ""
            except (RateLimitError, APIConnectionError) as e:
                store.record_usage(self.run_id, node, self.model, None, None,
                                   int((time.perf_counter() - t0) * 1000), False, f"{type(e).__name__}: {e}")
            except APIStatusError as e:
                store.record_usage(self.run_id, node, self.model, None, None,
                                   int((time.perf_counter() - t0) * 1000), False, f"HTTP {e.status_code}: {e}")
                if e.status_code < 500:
                    raise LLMError(f"LLM request rejected (HTTP {e.status_code}): {str(e)[:300]}") from None
            time.sleep(delay)
            delay *= 2
        raise LLMError("LLM unavailable after 5 attempts (rate limit or network)")

    def structured(self, node: str, system: str, user: str, schema: type[T], max_tokens: int = 1800,
                   temperature: float = 0.2) -> T:
        # Reasoning models spend hidden reasoning tokens from the same budget: give them room.
        max_tokens = int(max_tokens * get_settings().llm_token_multiplier)
        shape = json.dumps(schema.model_json_schema(), separators=(",", ":"))
        messages = [
            {"role": "system", "content": system + "\n\nReply with ONE JSON object only, matching this JSON "
                                                   f"schema (no prose, no markdown):\n{shape}"},
            {"role": "user", "content": user},
        ]
        text, finish = self._chat(node, messages, max_tokens, temperature)
        try:
            return schema.model_validate_json(_extract_json(text))
        except (ValidationError, ValueError) as e:
            if finish == "length" or not text.strip():
                problem = "Your previous reply was cut off or empty."
                max_tokens = int(max_tokens * 1.5)
            else:
                problem = f"Your previous reply did not match the schema: {str(e)[:800]}."
                messages = messages + [{"role": "assistant", "content": text[:4000]}]
            messages = messages + [{"role": "user", "content": problem + " Reply again with ONE complete JSON "
                                                                          "object only, as short as possible."}]
            text, _ = self._chat(node + ":repair", messages, max_tokens, temperature)
            try:
                return schema.model_validate_json(_extract_json(text))
            except (ValidationError, ValueError) as e2:
                raise LLMError(f"{node}: model output did not match the schema twice: {str(e2)[:300]}") from None
