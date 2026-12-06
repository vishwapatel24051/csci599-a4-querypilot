"""QueryPilot web API + UI (FastAPI). Bound to 127.0.0.1 by Docker Compose.

The approval surface is a plain web form (non-developer reachable). Live agent steps stream to the
browser over Server-Sent Events, read from the run_events table, so the stream also works after a restart.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict, deque
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from ..agent import router, runner
from ..approval import service
from ..config import get_settings, speedup_threshold
from ..db import connect
from ..memory import store
from ..rag import retriever
from ..tools.inspector import load_catalog

WEB = Path(__file__).resolve().parents[1] / "web"
RESULTS = Path(__file__).resolve().parents[3] / "evals" / "results"
app = FastAPI(title="QueryPilot", docs_url="/api/docs")
app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.middleware("http")
async def revalidate_ui(request: Request, call_next):
    # The page and its scripts are small: make browsers re-check them (ETag) so a rebuilt UI is never served stale.
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response

# ------------------------------------------------------------------ guardrail: API rate limits
_LIMITS = {"run": (6, 60), "decision": (20, 60), "save": (20, 60)}
_hits: dict[str, deque] = defaultdict(deque)


def rate_limit(bucket: str) -> None:
    n, window = _LIMITS[bucket]
    q, now = _hits[bucket], time.monotonic()
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= n:
        raise HTTPException(429, f"rate limit: at most {n} {bucket} requests per {window}s")
    q.append(now)


@app.on_event("startup")
def startup() -> None:
    store.migrate()
    retriever.load_snapshot(18)
    runner.graph()


def _json(obj):
    return JSONResponse(json.loads(json.dumps(obj, default=str)))


# ------------------------------------------------------------------ pages
@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


@app.get("/api/health")
def health():
    with connect("agent_ro") as conn:
        cat, _ = load_catalog(conn)
    s = get_settings()
    local_ok, local_detail = router.local_status() if s.llm_routing != "cloud" else (False, "routing mode is cloud")
    return {"ok": True, "model": s.nim_model, "server_version_num": cat.server_version_num,
            "routing": {"mode": s.llm_routing, "local_model": s.local_model, "local_ok": local_ok,
                        "local_detail": local_detail, "policy": {k: v for k, v in router.policy().items()
                                                                 if not k.startswith("_")}},
            "database": cat.database, "timezone": cat.db_timezone, "threshold": speedup_threshold(),
            "schema_hash": cat.schema_hash()[:12]}


# ------------------------------------------------------------------ saved queries
class NewQuery(BaseModel):
    query_key: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,60}$")
    title: str = Field(min_length=1, max_length=120)
    sql: str = Field(min_length=1, max_length=20000)
    author: str = Field(default="developer", max_length=80)


@app.get("/api/queries")
def queries():
    return _json(service.list_queries())


@app.post("/api/queries", status_code=201)
def save_query(q: NewQuery):
    rate_limit("save")
    try:
        return _json(service.save_user_query(q.query_key, q.title, q.sql, q.author))
    except service.Refused as e:
        raise HTTPException(400, f"query rejected: {e}")


# ------------------------------------------------------------------ runs
class StartRun(BaseModel):
    query_key: str
    version: int | None = None
    local_only: bool = False          # "keep this run on this machine": every LLM step on the local model


@app.post("/api/runs", status_code=202)
def start(r: StartRun):
    rate_limit("run")
    try:
        return {"run_id": runner.start_run(r.query_key, r.version, background=True, local_only=r.local_only,
                                           latest_only=True)}
    except (runner.Busy, runner.OlderVersion) as e:
        raise HTTPException(409, str(e))
    except runner.LocalUnavailable as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.get("/api/runs")
def runs():
    return _json(store.list_runs())


@app.get("/api/runs/{run_id}")
def run_detail(run_id: str):
    run = store.get_run(run_id)
    if not run:
        raise HTTPException(404, "no such run")
    st = runner.state(run_id) or {}
    keep = ("status", "attempts", "retrieval", "approval_id", "best", "decision", "target_after", "memory_hits", "error")
    detail = {k: st.get(k) for k in keep}
    ins = st.get("inspection") or {}
    detail["inspection"] = {k: ins.get(k) for k in ("plan_lines", "target_timing", "stats", "tables",
                                                    "server_version_num", "timezone", "schema")}
    detail["waiting_for_approval"] = runner.waiting_for_approval(run_id)
    return _json({"run": run, "state": detail, "usage": store.run_usage(run_id)})


@app.get("/api/runs/{run_id}/events")
async def run_events(run_id: str, request: Request, after: int = 0):
    if not store.get_run(run_id):
        raise HTTPException(404, "no such run")

    async def gen():
        seq = after
        idle = 0
        while not await request.is_disconnected():
            evs = await asyncio.to_thread(store.events_since, run_id, seq)
            for e in evs:
                seq = e["seq"]
                yield {"event": "step", "id": str(seq), "data": json.dumps(e, default=str)}
            run = await asyncio.to_thread(store.get_run, run_id)
            if evs:
                idle = 0
            elif run and run["status"] not in ("running",):
                idle += 1
                if idle > 3:
                    yield {"event": "end", "data": json.dumps({"status": run["status"]})}
                    return
            await asyncio.sleep(0.4)
    return EventSourceResponse(gen())


@app.get("/api/runs/{run_id}/sources")
def sources(run_id: str):
    st = runner.state(run_id) or {}
    r = st.get("retrieval") or {}
    cites = {"kept": [], "dropped": []}
    for a in st.get("attempts", []):
        cites["kept"] += [dict(c, attempt=a["n"]) for c in a["candidate"].get("citations_verified", [])]
        cites["dropped"] += [dict(c, attempt=a["n"]) for c in a["candidate"].get("citations_dropped", [])]
    items = [dict(i, relevance=r.get("graded", {}).get(i["chunk_id"])) for i in (r.get("items") or {}).values()]
    return _json({"rounds": r.get("log", []), "diagnosis": r.get("diagnosis"), "items": items, "citations": cites,
                  "server_version_num": (st.get("inspection") or {}).get("server_version_num")})


# ------------------------------------------------------------------ approvals (HITL)
class DecisionIn(BaseModel):
    action: str = Field(pattern="^(approve|reject)$")
    token: str = Field(min_length=10, max_length=200)
    reviewer: str = Field(min_length=1, max_length=80)


@app.get("/api/approvals")
def approvals(status: str | None = None):
    return _json(service.list_approvals(status))


@app.get("/api/approvals/{approval_id}")
def approval(approval_id: int, issue: bool = True):
    a = service.get_approval(approval_id)
    if not a:
        raise HTTPException(404, "no such approval")
    a["token"] = service.issue_token(approval_id) if issue and a["status"] == "pending" else None
    a.pop("change_sql", None)
    return _json(a)


@app.post("/api/approvals/{approval_id}/decision")
def decide(approval_id: int, d: DecisionIn):
    rate_limit("decision")
    a = service.get_approval(approval_id)
    if not a:
        raise HTTPException(404, "no such approval")
    run_id = a["run_id"]
    if store.get_run(run_id) and runner.waiting_for_approval(run_id):
        reason = service.precheck(approval_id, d.token)
        if reason:
            return {"status": "refused", "reason": reason, "approval_id": approval_id, "path": "precheck"}
        runner.resume(run_id, d.model_dump(), background=False)
        dec = (runner.state(run_id) or {}).get("decision") or {}
        return _json({**dec, "approval_id": approval_id, "path": "graph resume -> executor"})
    # Nothing is waiting (e.g. a resubmitted/replayed approval): the executor decides, in its transaction.
    res = service.apply(approval_id, d.token, d.reviewer) if d.action == "approve" else \
        service.reject(approval_id, d.token, d.reviewer)
    return _json({**res.__dict__, "path": "executor (no paused run)"})


# ------------------------------------------------------------------ memory, target, safety
@app.get("/api/memory")
def memory(table: str | None = None):
    return _json(store.history(table))


@app.get("/api/target/indexes")
def target_indexes():
    with connect("agent_ro") as conn:
        cat, _ = load_catalog(conn)
    return {t: tb.indexes for t, tb in cat.tables.items()}


@app.get("/api/safety")
def safety():
    f = RESULTS / "adversarial_summary.json"
    return _json(json.loads(f.read_text()) if f.exists() else {"attacks": [], "note": "not run yet"})
