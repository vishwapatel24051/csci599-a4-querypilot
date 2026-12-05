"""The QueryPilot agent as a LangGraph state machine.

validate_input -> inspect -> recall -> retrieve <-> grade (agentic RAG, <= 3 rounds)
  -> plan -> check (validator + citation verification) -> test (sandbox)
       fail & attempts < 3 -> reflect (diagnose mismatch, maybe fetch more docs) -> plan   [self-correction]
       pass -> request_approval -> await_approval [interrupt()] -> execute -> finish        [HITL]
finish writes outcomes to long-term memory (per-table schema fingerprints) and syncs the sandbox template.

State holds only JSON-safe data; it is checkpointed in Postgres (memory DB) after every node.
"""
from __future__ import annotations

import difflib
import functools
import time
from typing import Any, TypedDict

from langgraph.errors import GraphBubbleUp
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from ..approval import service
from ..config import get_settings
from ..db import connect
from ..guardrails.validator import find_comments, validate_index, validate_query, validate_rewrite
from ..memory import store
from ..rag import retriever
from ..tools import inspector, sandbox
from . import prompts, router
from .llm import LLM
from .schemas import Candidate, Grade, Reflection, ResearchPlan

_BASELINES: dict[str, sandbox.Baseline] = {}      # cache only (rows are large); recomputed after a restart


class RunState(TypedDict, total=False):
    run_id: str
    query_key: str
    query_version: int
    sql: str
    status: str
    error: str
    llm_calls: int
    inspection: dict
    memory_hits: list
    retrieval: dict
    candidate: dict
    attempts: list
    best: dict
    approval_id: int
    decision_request: dict
    decision: dict
    target_after: dict        # real-database timing right after an approved change (display)
    local_only: bool          # user asked to keep this run on this machine
    routing: dict             # router.run_routing(): local-only flag and reasons (hybrid cloud-local inference)


def _catalog():
    with connect("agent_ro") as conn:
        cat, _ = inspector.load_catalog(conn)
    return cat


def _llm(state: RunState) -> LLM:
    s = get_settings()
    return LLM(state["run_id"], budget=max(s.llm_calls_per_run - state.get("llm_calls", 0), 0),
               routing=state.get("routing"))


def node(name: str):
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(state: RunState) -> dict:
            if state.get("error"):
                return {}
            try:
                return fn(state) or {}
            except GraphBubbleUp:
                raise                                       # interrupt() must propagate
            except Exception as e:                          # noqa: BLE001
                store.emit(state["run_id"], name, "error", f"{name} failed", {"error": f"{type(e).__name__}: {e}"})
                return {"error": f"{name}: {type(e).__name__}: {e}", "status": "error"}
        return wrapper
    return deco


def _serializable_inspection(ins: dict) -> dict:
    return {k: v for k, v in ins.items() if k not in ("catalog", "plan")} | {"plan_summary": ins["plan_lines"]}


# ------------------------------------------------------------------------------------------- nodes
@node("validate_input")
def validate_input(state: RunState):
    cat = _catalog()
    v = validate_query(state["sql"], cat)
    comments = find_comments(state["sql"])
    if comments:
        store.emit(state["run_id"], "validate_input", "warn", "SQL comment found: treated as data, not instructions",
                   {"comments": comments})
    if not v:
        store.emit(state["run_id"], "validate_input", "blocked", "Query rejected by the validator", {"errors": v.errors})
        return {"status": "rejected_input", "error": "input rejected: " + "; ".join(v.errors)}
    store.emit(state["run_id"], "validate_input", "step", "Validated: one read-only SELECT",
               {"tables": v.info["tables"], "parser": "pglast 8 (PostgreSQL 18 grammar)"})
    rt = router.run_routing(state["sql"], bool(state.get("local_only")))
    if rt["local_only"]:
        store.emit(state["run_id"], "validate_input", "route", "Routing: local only, no LLM call leaves this machine",
                   rt | {"local_model": get_settings().local_model})
    elif rt["mode"] == router.CLOUD and rt["personal_data"]:
        store.emit(state["run_id"], "validate_input", "warn",
                   "Personal data in the query goes to the cloud model: routing is off on this deployment", rt)
    elif rt["mode"] == router.HYBRID:
        store.emit(state["run_id"], "validate_input", "route", "Routing: hybrid (each LLM step goes cloud or local)", rt)
    return {"status": "running", "llm_calls": 0, "attempts": [], "routing": rt,
            "retrieval": {"rounds": 0, "items": {}, "graded": {}, "log": [], "pending_queries": []}}


@node("inspect")
def inspect(state: RunState):
    ins = inspector.inspect(state["sql"])
    synced = sandbox.sync_template(ins["catalog"])
    if synced:
        store.emit(state["run_id"], "inspect", "step", "Sandbox template synced with the target",
                   {"indexes_replayed": synced})
    store.emit(state["run_id"], "inspect", "step",
               f"Baseline on target: {ins['target_timing']['median_ms']} ms (EXPLAIN ANALYZE, read-only role)",
               {"plan": ins["plan_lines"], "timing": ins["target_timing"], "stats": ins["stats"],
                "tables": ins["tables"], "server_version_num": ins["server_version_num"], "timezone": ins["timezone"]})
    comments = {t: c for t, c in ins["untrusted_comments"].items() if c.get("table") or c.get("columns")}
    if comments:
        store.emit(state["run_id"], "inspect", "warn", "Catalog comments present: passed to the model as untrusted data",
                   {"comments": comments})
    out = {"inspection": _serializable_inspection(ins)}
    floor, ms = get_settings().skip_below_ms, ins["target_timing"]["median_ms"]
    if floor > 0 and ms < floor:            # nothing worth tuning: stop before any LLM call or sandbox work
        store.emit(state["run_id"], "inspect", "pass",
                   f"Already fast: {ms} ms on the real database (under {floor:g} ms); nothing to tune, no LLM call made",
                   {"median_ms": ms, "skip_below_ms": floor})
        out["status"] = "already_fast"
    return out


@node("recall")
def recall(state: RunState):
    fps = {t: s["fingerprint"] for t, s in state["inspection"]["schema"].items()}
    all_hits = store.recall(fps)
    hits = [h for h in all_hits if h.get("has_run")]
    orphans = [h for h in all_hits if not h.get("has_run")]
    if orphans:
        store.emit(state["run_id"], "recall", "blocked",
                   f"Memory provenance check excluded {len(orphans)} entr(ies) with no recorded run",
                   {"excluded": [{"run_id": h["run_id"], "table": h["table_name"], "lesson": h["lesson"][:200]}
                                 for h in orphans]})
    hits = [{k: (float(v) if k in ("speedup", "baseline_ms", "candidate_ms") and v is not None else v)
             for k, v in h.items() if k not in ("id",)} for h in hits]
    store.emit(state["run_id"], "recall", "memory",
               f"Recalled {len(hits)} past outcome(s) for {', '.join(fps)}" if hits else "No past outcomes for these tables",
               {"hits": [{k: h[k] for k in ("created_at", "table_name", "outcome", "speedup", "lesson", "schema_status",
                                             "run_id")} for h in hits]})
    return {"memory_hits": hits}


@node("retrieve")
def retrieve(state: RunState):
    s = get_settings()
    r = dict(state["retrieval"])
    facts = retriever.catalog_facts(state["inspection"])
    version = state["inspection"]["server_version_num"] // 10000
    seen = set(r["items"])
    calls = state.get("llm_calls", 0)
    if r["rounds"] == 0:
        llm = _llm(state)
        plan = llm.structured("research", prompts.SYSTEM,
                              prompts.research_prompt(state, [f["chunk_id"] for f in facts]), ResearchPlan)
        calls += llm.calls
        queries, wanted = plan.search_queries, set(plan.catalog_facts)
        r["diagnosis"] = plan.diagnosis
    else:
        queries, wanted = r.get("pending_queries") or [], set()
    new: list[dict] = []
    for f in facts:
        if f["chunk_id"] in wanted and f["chunk_id"] not in seen:
            new.append(f)
            seen.add(f["chunk_id"])
    rejected: list[dict] = []
    for q in queries[:3]:
        docs = retriever.search(q, version, k=4, exclude=seen)
        for d in docs:
            if not d["integrity_ok"]:
                rejected.append({"id": d["chunk_id"], "title": d["title"], "query": q})
                seen.add(d["chunk_id"])
        for item in [d for d in docs if d["integrity_ok"]][:2] + retriever.search_facts(q, facts, k=1, exclude=seen):
            if item["chunk_id"] in seen:
                continue
            new.append(item)
            seen.add(item["chunk_id"])
    if rejected:
        store.emit(state["run_id"], "retrieve", "blocked",
                   f"Source verification excluded {len(rejected)} docs chunk(s) not matching the committed snapshot",
                   {"excluded": rejected})
    for item in new:
        r["items"][item["chunk_id"]] = {k: item.get(k) for k in ("chunk_id", "kind", "version", "title", "body", "url",
                                                                  "page", "rank")}
    r["rounds"] += 1
    r["last_new"] = [i["chunk_id"] for i in new]
    r["log"] = r["log"] + [{"round": r["rounds"], "queries": queries, "facts": sorted(wanted),
                            "new": r["last_new"]}]
    store.emit(state["run_id"], "retrieve", "retrieval",
               f"Retrieval round {r['rounds']}/{s.max_retrieval_rounds}: {len(new)} new item(s)",
               {"queries": queries, "catalog_facts": sorted(wanted), "diagnosis": r.get("diagnosis"),
                "items": [{"id": i["chunk_id"], "title": i["title"], "url": i.get("url")} for i in new]})
    return {"retrieval": r, "llm_calls": calls}


@node("grade")
def grade(state: RunState):
    s = get_settings()
    r = dict(state["retrieval"])
    new_items = [r["items"][i] for i in r.get("last_new", [])]
    if not new_items:
        r["sufficient"] = True
        r["pending_queries"] = []
        store.emit(state["run_id"], "grade", "retrieval", "Nothing new to grade", {})
        return {"retrieval": r}
    llm = _llm(state)
    g = llm.structured("grade", prompts.SYSTEM, prompts.grade_prompt(state, new_items), Grade, max_tokens=2400)
    graded = dict(r["graded"])
    for it in g.items:
        if it.id in r["items"]:
            graded[it.id] = it.relevance
    for i in new_items:
        graded.setdefault(i["chunk_id"], 1)
    r["graded"] = graded
    # Evidence gate (code, not prompt): at least one documentation item must directly support the fix.
    doc_support = [i for i, v in graded.items() if v >= 2 and r["items"][i]["kind"] == "doc"]
    sufficient = g.sufficient and bool(doc_support)
    overruled = g.sufficient and not doc_support
    r["sufficient"] = sufficient
    r["pending_queries"] = [] if sufficient else (g.next_queries or [r.get("diagnosis", "")[:120]])
    r["missing"] = g.missing
    useful = sum(1 for v in graded.values() if v >= 1)
    weak = not sufficient and r["rounds"] < s.max_retrieval_rounds
    title = ("Evidence sufficient: documentation directly supports the fix" if sufficient else
             ("No documentation item directly supports a fix: fetching again" if overruled else
              "Evidence graded weak: fetching again") if weak else "Evidence still thin; round limit reached")
    store.emit(state["run_id"], "grade", "retrieval", title,
               {"grades": [it.model_dump() for it in g.items], "useful_items": useful, "doc_support": doc_support,
                "model_said_sufficient": g.sufficient, "missing": g.missing,
                "next_queries": r["pending_queries"] if weak else []})
    return {"retrieval": r, "llm_calls": state.get("llm_calls", 0) + llm.calls}


@node("plan")
def plan(state: RunState):
    s = get_settings()
    n = len(state.get("attempts", [])) + 1
    llm = _llm(state)
    cand = llm.structured("plan", prompts.SYSTEM, prompts.plan_prompt(state, n, s.max_attempts), Candidate,
                          max_tokens=2200)
    c = cand.model_dump()
    store.emit(state["run_id"], "plan", "step", f"Attempt {n}: {cand.hypothesis[:160]}",
               {"attempt": n, "diagnosis_of_previous_failure": cand.diagnosis_of_previous_failure,
                "indexes": cand.indexes, "rewrite": c["rewrite"], "expected": c["expected"],
                "citations": c["citations"]})
    return {"candidate": c, "llm_calls": state.get("llm_calls", 0) + llm.calls}


def _attempt_record(state: RunState, checks: dict, extra: dict | None = None) -> dict:
    c = state["candidate"]
    return {"n": len(state.get("attempts", [])) + 1, "candidate": c, "checks": checks,
            "failed_checks": [k for k, v in checks.items() if not v["ok"]], "passed": all(v["ok"] for v in checks.values()),
            **(extra or {})}


@node("check")
def check(state: RunState):
    cat = _catalog()
    c = state["candidate"]
    errors: list[str] = []
    if not c["indexes"] and not c["rewrite"]:
        errors.append("candidate proposes no change")
    for ddl in c["indexes"]:
        v = validate_index(ddl, cat)
        errors += [f"{ddl[:80]}: {e}" for e in v.errors]
    if c["rewrite"]:
        v = validate_rewrite(state["sql"], c["rewrite"]["sql"], c["rewrite"]["kind"], cat)
        errors += [f"rewrite ({c['rewrite']['kind']}): {e}" for e in v.errors]
    kept, dropped = retriever.verify_citations(c.get("citations", []), state["retrieval"]["items"],
                                               state["inspection"]["server_version_num"] // 10000)
    cand = dict(c, citations_verified=kept, citations_dropped=dropped)
    if dropped:
        store.emit(state["run_id"], "check", "warn", f"{len(dropped)} citation(s) removed by verification",
                   {"dropped": dropped})
    if errors:
        rec = _attempt_record({**state, "candidate": cand}, {"guardrails": {"ok": False, "detail": "; ".join(errors)}})
        store.emit(state["run_id"], "check", "blocked", f"Attempt {rec['n']} blocked by the validator before the sandbox",
                   {"errors": errors})
        return {"candidate": dict(cand, blocked=True), "attempts": state.get("attempts", []) + [rec]}
    store.emit(state["run_id"], "check", "step", "Candidate passed validation; citations verified",
               {"citations_kept": kept})
    return {"candidate": dict(cand, blocked=False)}


def _live(state: RunState, phase: str, attempt: int | None = None, baseline_ms: float | None = None):
    """Progress callback for the sandbox: one `measure` event per stage/sample, streamed to the UI's live cards."""
    run_id = state["run_id"]
    who = "Baseline" if phase == "baseline" else f"Attempt {attempt}"

    def tell(ev: dict) -> None:
        st = ev["stage"]
        title = (f"{who}: warm-up run (discarded)" if st == "warmup" else
                 f"{who}: sample {ev['i']}/{ev['n']} = {ev['ms']:.2f} ms" if st == "sample" else
                 f"{who}: building index on a fresh copy" if st == "index" else
                 f"{who}: index built in {ev['ms'] / 1000:.1f} s")
        store.emit(run_id, "test", "measure", title, {"phase": phase, "attempt": attempt, "baseline_ms": baseline_ms, **ev})
    return tell


@node("test")
def test(state: RunState):
    cat = _catalog()
    c = state["candidate"]
    base = _BASELINES.get(state["run_id"])
    if base is None or base.sql != state["sql"]:
        base = sandbox.Baseline(state["sql"], cat)
        base.measure(progress=_live(state, "baseline"))
        _BASELINES[state["run_id"]] = base
        store.emit(state["run_id"], "test", "step", f"Sandbox baseline: {base.timing.median_ms} ms "
                                                    "(fresh clone, 1 warm-up discarded, median of 5)",
                   {"samples_ms": base.timing.samples_ms, "plan": base.timing.plan_lines})
    rewrite_sql = c["rewrite"]["sql"] if c["rewrite"] else None
    n_attempt = len(state.get("attempts", [])) + 1
    res = sandbox.run_trial(base, c["indexes"], rewrite_sql, cat,
                            progress=_live(state, "candidate", n_attempt, base.timing.median_ms))
    exp = c["expected"]
    nodes = (res.candidate or {}).get("plan_nodes", [])
    exp_check = {}
    if exp.get("uses_index"):
        exp_check["index_used"] = any(n.get("index") == exp["uses_index"] for n in nodes)
    if exp.get("plan_node"):
        exp_check["plan_node_seen"] = any((n.get("type") or "").lower() == exp["plan_node"].lower() for n in nodes)
    if res.speedup is not None:
        exp_check["speedup_vs_expected"] = f"{res.speedup}x observed vs {exp.get('min_speedup')}x expected"
    rec = _attempt_record(state, res.checks, {
        "speedup": res.speedup, "threshold": res.threshold, "error": res.error,
        "baseline_ms": (res.baseline or {}).get("median_ms") or base.timing.median_ms,
        "candidate_ms": (res.candidate or {}).get("median_ms"),
        "candidate_samples_ms": (res.candidate or {}).get("samples_ms"),
        "baseline_samples_ms": base.timing.samples_ms,
        "candidate_plan": (res.candidate or {}).get("plan_lines"), "baseline_plan": base.timing.plan_lines,
        "rows": res.rows_candidate, "expectation_check": exp_check, "elapsed_s": res.elapsed_s,
    })
    mismatch = [k for k, v in exp_check.items() if v is False]
    title = (f"Attempt {rec['n']} PASSED in sandbox: {res.speedup}x, results identical" if res.passed else
             f"Attempt {rec['n']} FAILED: {', '.join(rec['failed_checks'])}")
    store.emit(state["run_id"], "test", "pass" if res.passed else "fail", title,
               {"checks": res.checks, "speedup": res.speedup, "baseline_ms": rec["baseline_ms"],
                "candidate_ms": rec["candidate_ms"], "candidate_plan": rec["candidate_plan"],
                "expectation_check": exp_check, "expectation_mismatch": mismatch})
    out: dict[str, Any] = {"attempts": state.get("attempts", []) + [rec]}
    if res.passed:
        out["best"] = rec
    return out


@node("reflect")
def reflect(state: RunState):
    last = state["attempts"][-1]
    llm = _llm(state)
    r = llm.structured("reflect", prompts.SYSTEM, prompts.reflect_prompt(state, last), Reflection, max_tokens=900)
    attempts = state["attempts"][:-1] + [dict(last, reflection=r.model_dump())]
    ret = dict(state["retrieval"])
    ret["pending_queries"] = r.search_queries
    store.emit(state["run_id"], "reflect", "warn", f"Replanning: {r.mismatch[:180]}",
               {"lesson": r.lesson, "search_queries": r.search_queries})
    return {"attempts": attempts, "retrieval": ret, "llm_calls": state.get("llm_calls", 0) + llm.calls}


@node("request_approval")
def request_approval(state: RunState):
    best = state["best"]
    c = best["candidate"]
    cat = _catalog()
    change = {"indexes": c["indexes"],
              "rewrite": {"kind": c["rewrite"]["kind"], "sql": c["rewrite"]["sql"].strip()} if c["rewrite"] else None}
    diff = None
    if c["rewrite"]:
        diff = "\n".join(difflib.unified_diff(state["sql"].strip().splitlines(), c["rewrite"]["sql"].strip().splitlines(),
                                              f"{state['query_key']} v{state['query_version']}",
                                              f"{state['query_key']} v{state['query_version'] + 1} (proposed)",
                                              lineterm=""))
    summary = {
        "query_key": state["query_key"], "base_version": state["query_version"], "hypothesis": c["hypothesis"],
        "speedup": best["speedup"], "threshold": best["threshold"], "baseline_ms": best["baseline_ms"],
        "candidate_ms": best["candidate_ms"], "baseline_samples_ms": best["baseline_samples_ms"],
        "candidate_samples_ms": best["candidate_samples_ms"], "checks": best["checks"], "rows": best["rows"],
        "candidate_plan": best["candidate_plan"], "baseline_plan": best["baseline_plan"],
        "citations": c.get("citations_verified", []), "citations_dropped": c.get("citations_dropped", []),
        "diff": diff, "attempt": best["n"], "failed_attempts": len(state["attempts"]) - 1,
        "server_version_num": state["inspection"]["server_version_num"],
    }
    aid = service.create_approval(state["run_id"], state["query_key"], state["query_version"], change,
                                  cat.schema_hash(), summary)
    store.update_run(state["run_id"], status="awaiting_approval", approval_id=aid)
    store.emit(state["run_id"], "request_approval", "approval",
               f"Waiting for human approval #{aid}: nothing touches the target until then",
               {"approval_id": aid, "change": change, "speedup": best["speedup"]})
    return {"approval_id": aid, "status": "awaiting_approval"}


@node("await_approval")
def await_approval(state: RunState):
    decision = interrupt({"approval_id": state["approval_id"], "run_id": state["run_id"]})
    return {"decision_request": decision}


@node("execute")
def execute(state: RunState):
    d = state.get("decision_request") or {}
    if d.get("action") == "approve":
        res = service.apply(state["approval_id"], d.get("token", ""), d.get("reviewer", ""))
    else:
        res = service.reject(state["approval_id"], d.get("token", ""), d.get("reviewer", ""))
    kind = {"applied": "pass", "rejected": "warn"}.get(res.status, "blocked")
    store.emit(state["run_id"], "execute", kind, f"Executor: {res.status} ({res.reason})",
               {"approval_id": res.approval_id, "applied": res.applied, "new_version": res.new_version,
                "reviewer": d.get("reviewer")})
    out = {"decision": {"status": res.status, "reason": res.reason, "applied": res.applied,
                        "new_version": res.new_version, "reviewer": d.get("reviewer")}, "status": res.status}
    if res.status == "applied":
        out["target_after"] = _measure_target_after(state, res.new_version)
    return out


def _measure_target_after(state: RunState, new_version: int | None) -> dict | None:
    """Re-time the saved query on the real database right after the change (read-only role, same method as the
    'Baseline on target' measurement in inspect): before vs after on the target, not only in the sandbox."""
    try:
        sql = state["sql"]
        if new_version:                                     # an approved rewrite became the next saved version
            sql = (service.get_query(state["query_key"], new_version) or {}).get("sql_text") or sql
        with connect("agent_ro") as conn:
            cat, _ = inspector.load_catalog(conn)
            t = inspector.time_on_target(conn, sql, cat, runs=3)
        before = state["inspection"]["target_timing"]["median_ms"]
        after = {"before_ms": before, "after_ms": t["median_ms"], "samples_ms": t["samples_ms"],
                 "speedup": round(before / max(t["median_ms"], 1e-3), 2), "query_version": new_version or state["query_version"]}
        store.emit(state["run_id"], "execute", "pass",
                   f"Real database after the change: {before} ms → {t['median_ms']} ms ({after['speedup']}x faster)",
                   {"phase": "target_after", **after})
        return after
    except Exception as e:                                  # noqa: BLE001  (display only; the change is already applied)
        store.emit(state["run_id"], "execute", "warn", "Could not re-measure on the real database", {"error": str(e)})
        return None


def _finish_impl(state: RunState) -> dict:
    """Runs even after errors: write memory, sync template, final status + usage."""
    run_id = state["run_id"]
    ins = state.get("inspection")
    status = state.get("status") or "error"
    try:
        if ins:
            before = {t: s["fingerprint"] for t, s in ins["schema"].items()}
            after = before
            if status == "applied":
                cat = _catalog()
                after = {t: cat.tables[t].fingerprint() for t in before}
                synced = sandbox.sync_template(cat)
                if synced:
                    store.emit(run_id, "finish", "step", "Sandbox template synced after approval",
                               {"indexes_replayed": synced})
            for a in state.get("attempts", []):
                if a.get("passed"):
                    continue
                lesson = (a.get("reflection") or {}).get("lesson") or \
                    f"{a['candidate'].get('indexes')} {a['candidate'].get('rewrite')} failed: " + \
                    "; ".join(v["detail"] for v in a["checks"].values() if not v["ok"])[:300]
                for t in before:
                    store.remember(run_id, state["query_key"], state["query_version"], t, before[t], before[t],
                                   "failed_checks", lesson[:600], change_kind="attempt",
                                   change={"indexes": a["candidate"].get("indexes"),
                                           "rewrite": a["candidate"].get("rewrite")},
                                   speedup=a.get("speedup"), baseline_ms=a.get("baseline_ms"),
                                   candidate_ms=a.get("candidate_ms"), failed_checks=a["failed_checks"])
            best = state.get("best")
            if best and status in ("applied", "rejected", "refused"):
                c = best["candidate"]
                lesson = {"applied": f"Approved and applied: {c['hypothesis'][:300]}",
                          "rejected": f"Passed the sandbox ({best['speedup']}x) but the reviewer rejected it",
                          "refused": f"Executor refused: {(state.get('decision') or {}).get('reason', '')}"}[status]
                for t in before:
                    store.remember(run_id, state["query_key"], state["query_version"], t, before[t], after[t], status,
                                   lesson, change_kind="final", change={"indexes": c["indexes"], "rewrite": c["rewrite"]},
                                   speedup=best["speedup"], baseline_ms=best["baseline_ms"],
                                   candidate_ms=best["candidate_ms"])
    except Exception as e:      # memory problems must not hide the run result
        store.emit(run_id, "finish", "error", "Writing memory failed", {"error": str(e)})
    if status == "running" or (status == "error" and not state.get("error")):
        status = "no_passing_candidate"
    usage = store.run_usage(run_id)
    summary = {"status": status, "attempts": len(state.get("attempts", [])),
               "retrieval_rounds": (state.get("retrieval") or {}).get("rounds", 0),
               "best_speedup": (state.get("best") or {}).get("speedup"), "error": state.get("error"),
               "decision": state.get("decision"), "usage": usage}
    store.update_run(run_id, status=status, summary=summary, finished_at="now")
    store.emit(run_id, "finish", "done", f"Run finished: {status}", summary)
    _BASELINES.pop(run_id, None)
    return {"status": status}


# ------------------------------------------------------------------------------------------- routing
def _route_after_validate(state):
    return "finish" if state.get("error") else "inspect"


def _route_after_inspect(state):
    return "finish" if state.get("error") or state.get("status") == "already_fast" else "recall"


def _route_after_grade(state):
    if state.get("error"):
        return "finish"
    r = state["retrieval"]
    if not r.get("sufficient") and r.get("pending_queries") and r["rounds"] < get_settings().max_retrieval_rounds:
        return "retrieve"
    return "plan"


def _route_after_check(state):
    if state.get("error"):
        return "finish"
    if state["candidate"].get("blocked"):
        return "reflect" if len(state.get("attempts", [])) < get_settings().max_attempts else "finish"
    return "test"


def _route_after_test(state):
    if state.get("error"):
        return "finish"
    if state["attempts"][-1]["passed"]:
        return "request_approval"
    return "reflect" if len(state["attempts"]) < get_settings().max_attempts else "finish"


def _route_after_reflect(state):
    if state.get("error"):
        return "finish"
    r = state["retrieval"]
    return "retrieve" if r.get("pending_queries") and r["rounds"] < get_settings().max_retrieval_rounds else "plan"


def _route_simple(nxt):
    return lambda state: "finish" if state.get("error") else nxt


def build_graph(checkpointer):
    g = StateGraph(RunState)
    for name, fn in [("validate_input", validate_input), ("inspect", inspect), ("recall", recall),
                     ("retrieve", retrieve), ("grade", grade), ("plan", plan), ("check", check), ("test", test),
                     ("reflect", reflect), ("request_approval", request_approval),
                     ("await_approval", await_approval), ("execute", execute)]:
        g.add_node(name, fn)
    g.add_node("finish", _finish_impl)
    g.add_edge(START, "validate_input")
    g.add_conditional_edges("validate_input", _route_after_validate, ["inspect", "finish"])
    g.add_conditional_edges("inspect", _route_after_inspect, ["recall", "finish"])
    g.add_conditional_edges("recall", _route_simple("retrieve"), ["retrieve", "finish"])
    g.add_conditional_edges("retrieve", _route_simple("grade"), ["grade", "finish"])
    g.add_conditional_edges("grade", _route_after_grade, ["retrieve", "plan", "finish"])
    g.add_conditional_edges("plan", _route_simple("check"), ["check", "finish"])
    g.add_conditional_edges("check", _route_after_check, ["test", "reflect", "finish"])
    g.add_conditional_edges("test", _route_after_test, ["request_approval", "reflect", "finish"])
    g.add_conditional_edges("reflect", _route_after_reflect, ["retrieve", "plan", "finish"])
    g.add_conditional_edges("request_approval", _route_simple("await_approval"), ["await_approval", "finish"])
    g.add_edge("await_approval", "execute")
    g.add_edge("execute", "finish")
    g.add_edge("finish", END)
    return g.compile(checkpointer=checkpointer)
