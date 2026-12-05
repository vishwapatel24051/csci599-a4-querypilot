"""Settings from environment (.env on the host for development, env_file in Docker Compose)."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # repo root (host) or /app/.. (container)
APP_DIR = Path(__file__).resolve().parents[1]
THRESHOLD_FILE = APP_DIR / "config" / "threshold.json"
ROUTING_FILE = APP_DIR / "config" / "routing.json"


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


@dataclass(frozen=True)
class Settings:
    target_host: str
    target_port: int
    sandbox_host: str
    sandbox_port: int
    memory_host: str
    memory_port: int
    agent_ro_password: str
    executor_password: str
    sandbox_runner_password: str
    memory_app_password: str
    approval_secret: str
    nvidia_api_key: str
    nim_base_url: str
    nim_model: str
    llm_rpm: int
    llm_calls_per_run: int
    max_attempts: int
    skip_below_ms: float        # a query already faster than this on the target is not tuned (0 = off)
    max_retrieval_rounds: int
    timing_runs: int
    warmup_runs: int
    memory_namespace: str
    llm_json_mode: bool
    llm_token_multiplier: float
    llm_routing: str            # cloud | hybrid | local (agent/router.py)
    ollama_url: str
    local_model: str
    local_num_ctx: int
    local_timeout_s: int

    def dsn(self, which: str, dbname: str | None = None) -> str:
        if which == "agent_ro":
            return self._dsn(self.target_host, self.target_port, dbname or "orders_demo", "agent_ro", self.agent_ro_password)
        if which == "executor":
            return self._dsn(self.target_host, self.target_port, dbname or "orders_demo", "executor", self.executor_password)
        if which == "sandbox":
            return self._dsn(self.sandbox_host, self.sandbox_port, dbname or "postgres", "sandbox_runner",
                             self.sandbox_runner_password)
        if which == "memory":
            return self._dsn(self.memory_host, self.memory_port, dbname or "qp_memory", "memory_app",
                             self.memory_app_password)
        raise ValueError(which)

    @staticmethod
    def _dsn(host, port, db, user, pw) -> str:
        return f"host={host} port={port} dbname={db} user={user} password={pw} application_name=querypilot"


@lru_cache
def get_settings() -> Settings:
    _load_dotenv()
    in_docker = os.environ.get("QP_IN_DOCKER") == "1"
    e = os.environ.get
    return Settings(
        target_host=e("QP_TARGET_HOST", "target" if in_docker else "127.0.0.1"),
        target_port=int(e("QP_TARGET_PORT", "5432" if in_docker else "55432")),
        sandbox_host=e("QP_SANDBOX_HOST", "sandbox" if in_docker else "127.0.0.1"),
        sandbox_port=int(e("QP_SANDBOX_PORT", "5432" if in_docker else "55433")),
        memory_host=e("QP_MEMORY_HOST", "memory" if in_docker else "127.0.0.1"),
        memory_port=int(e("QP_MEMORY_PORT", "5432" if in_docker else "55434")),
        agent_ro_password=e("AGENT_RO_PASSWORD", ""),
        executor_password=e("EXECUTOR_PASSWORD", ""),
        sandbox_runner_password=e("SANDBOX_RUNNER_PASSWORD", ""),
        memory_app_password=e("MEMORY_APP_PASSWORD", ""),
        approval_secret=e("APPROVAL_SECRET", ""),
        nvidia_api_key=e("NVIDIA_API_KEY", ""),
        nim_base_url=e("NIM_BASE_URL", "https://integrate.api.nvidia.com/v1"),
        nim_model=e("NIM_MODEL", ""),
        llm_rpm=int(e("QP_LLM_RPM", "30")),
        llm_calls_per_run=int(e("QP_LLM_CALLS_PER_RUN", "16")),
        max_attempts=int(e("QP_MAX_ATTEMPTS", "2")),             # the evaluation harness sets 3 explicitly
        skip_below_ms=float(e("QP_SKIP_BELOW_MS", "2")),         # the evaluation harness sets 0 (off)
        max_retrieval_rounds=int(e("QP_MAX_RETRIEVAL_ROUNDS", "3")),
        timing_runs=int(e("QP_TIMING_RUNS", "5")),
        warmup_runs=int(e("QP_WARMUP_RUNS", "1")),
        memory_namespace=e("QP_MEMORY_NAMESPACE", "app"),
        llm_json_mode=e("QP_LLM_JSON_MODE", "1") == "1",
        llm_token_multiplier=float(e("QP_LLM_TOKEN_MULTIPLIER", "2.5")),
        llm_routing=e("QP_LLM_ROUTING", "hybrid"),
        ollama_url=e("QP_OLLAMA_URL", "http://host.docker.internal:11434" if in_docker else "http://127.0.0.1:11434"),
        local_model=e("QP_LOCAL_MODEL", "gemma4:e4b"),
        local_num_ctx=int(e("QP_LOCAL_NUM_CTX", "16384")),
        local_timeout_s=int(e("QP_LOCAL_TIMEOUT_S", "240")),
    )


def speedup_threshold() -> float:
    """Frozen threshold chosen on the pilot queries (scripts/pilot_threshold.py)."""
    if not THRESHOLD_FILE.exists():
        raise RuntimeError("config/threshold.json missing: run scripts/pilot_threshold.py and freeze it first")
    return float(json.loads(THRESHOLD_FILE.read_text())["speedup_threshold"])
