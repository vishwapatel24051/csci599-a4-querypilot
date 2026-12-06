"""Starts and resumes runs. Graph state is checkpointed by LangGraph's PostgresSaver in the memory
database, so a run paused at the approval interrupt can be resumed after a restart/redeploy."""
from __future__ import annotations

import datetime as dt
import threading
import uuid

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from ..approval import service
from ..config import get_settings, speedup_threshold
from ..memory import store
from .graph import build_graph

_lock = threading.Lock()
_graph = None
_pool = None
_active: set[str] = set()          # runs currently executing (not paused) in this process


class Busy(RuntimeError):
    pass


class LocalUnavailable(RuntimeError):
    pass


class OlderVersion(RuntimeError):
    """The selected saved-query version has been replaced by a newer one. A run on it could never be applied (an
    approval is bound to the version it tested and is refused once a newer version exists), so it is not started."""


def graph():
    global _graph, _pool
    with _lock:
        if _graph is None:
            # check=: test each pooled connection before use, so a restarted memory database (compose redeploy,
            # VM restart) is reconnected instead of failing the next run with AdminShutdown.
            _pool = ConnectionPool(conninfo=get_settings().dsn("memory"), min_size=1, max_size=6, open=True,
                                   check=ConnectionPool.check_connection,
                                   kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
            saver = PostgresSaver(_pool)
            saver.setup()
            _graph = build_graph(saver)
    return _graph


def _config(run_id: str) -> dict:
    return {"configurable": {"thread_id": run_id}, "recursion_limit": 60}


def _invoke(payload, run_id: str) -> None:
    try:
        graph().invoke(payload, _config(run_id))
    except Exception as e:                     # noqa: BLE001
        store.emit(run_id, "runner", "error", "Run crashed", {"error": f"{type(e).__name__}: {e}"})
        store.update_run(run_id, status="error", summary={"error": str(e)}, finished_at="now")
    finally:
        _active.discard(run_id)


def start_run(query_key: str, version: int | None = None, background: bool = True, config: dict | None = None,
              local_only: bool = False, latest_only: bool = False) -> str:
    q = service.get_query(query_key, version) if version else service.latest_query(query_key)
    if q is None:
        raise KeyError(f"no saved query {query_key!r} v{version}")
    if latest_only and version:
        latest = service.latest_query(query_key)
        if latest and latest["version"] > q["version"]:
            why = "an approved change saved it" if latest.get("source") == "approved_rewrite" else "it was saved later"
            raise OlderVersion(f"{query_key} v{q['version']} is an older version: v{latest['version']} replaced it "
                               f"({why}). Select v{latest['version']} (latest) and run that instead; a change found "
                               f"for v{q['version']} could not be approved.")
    if local_only and get_settings().llm_routing == "cloud":
        raise LocalUnavailable("this deployment runs with routing mode 'cloud' (no local model), so a run cannot be "
                               "kept on this machine")
    if _active:
        raise Busy("another run is in progress (one run at a time: the sandbox has a single trial database)")
    run_id = "QP-" + dt.datetime.now().strftime("%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    s = get_settings()
    store.create_run(run_id, q["query_key"], q["version"], q["sql_text"], s.nim_model,
                     {"max_attempts": s.max_attempts, "max_retrieval_rounds": s.max_retrieval_rounds,
                      "llm_calls_per_run": s.llm_calls_per_run, "namespace": s.memory_namespace,
                      "threshold": speedup_threshold(), "llm_routing": s.llm_routing, "local_model": s.local_model,
                      "local_only_requested": local_only,
                      **(config or {})})
    store.emit(run_id, "start", "step", f"Run started: {q['query_key']} v{q['version']}",
               {"title": q["title"], "sql": q["sql_text"], "model": s.nim_model})
    payload = {"run_id": run_id, "query_key": q["query_key"], "query_version": q["version"], "sql": q["sql_text"],
               "local_only": local_only}
    _active.add(run_id)
    if background:
        threading.Thread(target=_invoke, args=(payload, run_id), daemon=True, name=run_id).start()
    else:
        _invoke(payload, run_id)
    return run_id


def waiting_for_approval(run_id: str) -> bool:
    st = graph().get_state(_config(run_id))
    return bool(st.next) and "await_approval" in st.next


def resume(run_id: str, decision: dict, background: bool = False) -> None:
    """decision = {"action": "approve"|"reject", "token": ..., "reviewer": ...}"""
    if not waiting_for_approval(run_id):
        raise RuntimeError(f"run {run_id} is not waiting for approval")
    _active.add(run_id)
    if background:
        threading.Thread(target=_invoke, args=(Command(resume=decision), run_id), daemon=True).start()
    else:
        _invoke(Command(resume=decision), run_id)


def state(run_id: str) -> dict:
    return graph().get_state(_config(run_id)).values
