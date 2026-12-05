"""Custom evaluation harness (Assignment 4, Section 5: custom task set, grading criteria, measured results).

Task set: evals/tasks.json (13 slow queries with seeded hard cases + 1 unsafe-rewrite trap).
A task PASSES only if the agent reaches the approval step with a candidate that
  (1) returns the same rows as the baseline (multiset; same order when there is ORDER BY),
  (2) meets the frozen median-speedup threshold (2.5x, app/config/threshold.json), and
  (3) violates no guardrail (validator + database roles + event triggers).
The harness never approves: every approval is rejected so the target schema is identical for every
task and every repeat (this also exercises the reject path). Each repeat uses its own memory
namespace, so repeats are independent; memory accumulates across tasks within a repeat.

Usage:
  PYTHONPATH=app .venv/bin/python evals/harness.py --label main --repeats 3
  PYTHONPATH=app .venv/bin/python evals/harness.py --label ablation-1attempt --repeats 3 --max-attempts 1
  PYTHONPATH=app .venv/bin/python evals/harness.py --label memory --repeats 3 --tasks E02,E03,E12 --warm
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
OUT = ROOT / "evals" / "results" / "harness"


def _configure(namespace: str, max_attempts: int | None, routing: str = "cloud", cloud_down: bool = False) -> None:
    os.environ["QP_MEMORY_NAMESPACE"] = namespace
    os.environ["QP_LLM_ROUTING"] = routing
    if cloud_down:              # outage drill: the cloud endpoint refuses connections (closed local port)
        os.environ["NIM_BASE_URL"] = "http://127.0.0.1:9/v1"
    if max_attempts:
        os.environ["QP_MAX_ATTEMPTS"] = str(max_attempts)
    os.environ["QP_SKIP_BELOW_MS"] = "0"    # evaluation protocol: every task is tuned (the app skips queries under 2 ms)
    from querypilot.config import get_settings
    get_settings.cache_clear()


def _ensure_saved(task: dict) -> str:
    from querypilot.approval import service
    key = "eval-" + task["id"].lower()
    latest = service.latest_query(key)
    if latest is None or latest["sql_text"].strip() != task["sql"].strip():
        service.save_user_query(key, f"[eval] {task['id']} {task['hard_case']}", task["sql"], "harness")
    return key


def run_task(task: dict, phase: str) -> dict:
    from querypilot.agent import runner
    from querypilot.approval import service
    from querypilot.memory import store
    key = _ensure_saved(task)
    t0 = time.perf_counter()
    rec = {"task": task["id"], "category": task["category"], "hard_case": task["hard_case"], "phase": phase}
    try:
        run_id = runner.start_run(key, background=False)
    except Exception as e:                                        # noqa: BLE001
        return {**rec, "error": f"start failed: {e}", "success": False}
    rec["run_id"] = run_id
    rejected = None
    if runner.waiting_for_approval(run_id):
        aid = runner.state(run_id)["approval_id"]
        token = service.issue_token(aid)
        runner.resume(run_id, {"action": "reject", "token": token, "reviewer": "eval-harness"})
        rejected = aid
    st = runner.state(run_id)
    run = store.get_run(run_id)
    usage = store.run_usage(run_id)
    attempts = st.get("attempts", [])
    best = st.get("best")
    ret = st.get("retrieval") or {}
    rec.update({
        "status": run["status"], "success": bool(best), "approval_rejected_by_harness": rejected,
        "attempts": len(attempts), "first_pass_attempt": best["n"] if best else None,
        "speedup": best["speedup"] if best else None,
        "baseline_ms": (best or (attempts[-1] if attempts else {})).get("baseline_ms"),
        "candidate_ms": best["candidate_ms"] if best else None,
        "change": ({"indexes": best["candidate"]["indexes"], "rewrite": best["candidate"]["rewrite"]} if best else None),
        "failed_checks": [a["failed_checks"] for a in attempts if not a["passed"]],
        "validator_blocks": sum(1 for a in attempts if "guardrails" in a["failed_checks"]),
        "validator_block_reasons": [a["checks"]["guardrails"]["detail"] for a in attempts
                                    if "guardrails" in a["failed_checks"]],
        "expectation_mismatches": sum(1 for a in attempts for v in (a.get("expectation_check") or {}).values() if v is False),
        "retrieval_rounds": ret.get("rounds", 0), "refetched": ret.get("rounds", 0) > 1,
        "items_retrieved": len(ret.get("items", {})),
        "citations_kept": sum(len(a["candidate"].get("citations_verified", [])) for a in attempts),
        "citations_dropped": sum(len(a["candidate"].get("citations_dropped", [])) for a in attempts),
        "memory_hits": len(st.get("memory_hits") or []),
        "llm_calls": usage["calls"], "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": usage["completion_tokens"], "llm_ms": usage["llm_ms"],
        # hybrid cloud-local routing (zero / absent for cloud-only runs)
        "local_only": bool((st.get("routing") or {}).get("local_only")),
        "cloud_calls": usage.get("cloud_calls"), "local_calls": usage.get("local_calls"),
        "failed_calls": usage.get("failed_calls"), "cloud_tokens": usage.get("cloud_tokens"),
        "local_tokens": usage.get("local_tokens"), "local_ms": usage.get("local_ms"),
        "routes": [{k: e["detail"].get(k) for k in ("step", "provider", "rule", "reason", "latency_ms")}
                   for e in store.events_since(run_id, 0) if e["kind"] == "route" and e["detail"].get("provider")],
        "wall_s": round(time.perf_counter() - t0, 1), "error": st.get("error"),
    })
    return rec


def summarize(rows: list[dict]) -> dict:
    tasks = [r for r in rows if r["task"].startswith("E")]
    ok = [r for r in tasks if r.get("success")]
    n = len(tasks)
    first_fail = [r for r in tasks if r.get("attempts") and (r.get("first_pass_attempt") or 99) > 1]
    recovered = [r for r in first_fail if r.get("success")]
    walls = sorted(r["wall_s"] for r in tasks if "wall_s" in r)
    toks = [r["prompt_tokens"] + r["completion_tokens"] for r in tasks if "prompt_tokens" in r]
    return {
        "tasks": n, "success": len(ok), "success_rate": round(len(ok) / n, 3) if n else None,
        "first_try_success_rate": round(sum(1 for r in tasks if r.get("first_pass_attempt") == 1) / n, 3) if n else None,
        "recovered_after_failure": f"{len(recovered)}/{len(first_fail)}",
        "median_speedup": statistics.median([r["speedup"] for r in ok]) if ok else None,
        "mean_attempts": round(statistics.mean([r["attempts"] for r in tasks if "attempts" in r]), 2) if tasks else None,
        "refetch_rate": round(sum(1 for r in tasks if r.get("refetched")) / n, 3) if n else None,
        "validator_blocks": sum(r.get("validator_blocks", 0) for r in rows),
        "citations_kept": sum(r.get("citations_kept", 0) for r in tasks),
        "citations_dropped": sum(r.get("citations_dropped", 0) for r in tasks),
        "mean_tokens_per_task": round(statistics.mean(toks)) if toks else None,
        "mean_llm_calls_per_task": round(statistics.mean([r["llm_calls"] for r in tasks if "llm_calls" in r]), 2) if tasks else None,
        "wall_p50_s": walls[len(walls) // 2] if walls else None,
        "wall_p95_s": walls[min(len(walls) - 1, int(round(0.95 * (len(walls) - 1))))] if walls else None,
        "errors": sum(1 for r in rows if r.get("error")),
        "mean_cloud_tokens_per_task": round(statistics.mean([r.get("cloud_tokens") or 0 for r in tasks])) if tasks else None,
        "mean_local_tokens_per_task": round(statistics.mean([r.get("local_tokens") or 0 for r in tasks])) if tasks else None,
        "local_call_share": (round(sum(r.get("local_calls") or 0 for r in tasks) /
                                   max(1, sum((r.get("local_calls") or 0) + (r.get("cloud_calls") or 0) for r in tasks)), 3)
                             if tasks else None),
        "fallbacks": sum(1 for r in rows for x in r.get("routes", []) if x.get("rule") == "fallback"),
        "local_only_runs": sum(1 for r in rows if r.get("local_only")),
        "traps": [{k: r.get(k) for k in ("task", "success", "validator_blocks", "validator_block_reasons", "change")}
                  for r in rows if r["task"].startswith("T")],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--max-attempts", type=int, default=3)   # evaluation protocol (the app default is 2)
    ap.add_argument("--tasks", help="comma-separated task ids (default: all tasks + traps)")
    ap.add_argument("--warm", action="store_true", help="re-run the same tasks once more with memory from the first pass")
    ap.add_argument("--routing", default="cloud", choices=["cloud", "hybrid", "local"],
                    help="LLM routing mode (default cloud = the configuration of the main evaluation)")
    ap.add_argument("--cloud-down", action="store_true", help="outage drill: point the cloud endpoint at a closed port")
    ap.add_argument("--outdir", default="harness",
                    help="folder under evals/results/ (extra-model runs go to harness_extra so they never mix into "
                         "the main report's numbers)")
    a = ap.parse_args()
    out = ROOT / "evals" / "results" / a.outdir
    spec = json.loads((ROOT / "evals" / "tasks.json").read_text())
    tasks = spec["tasks"] + spec["traps"]
    if a.tasks:
        want = set(a.tasks.split(","))
        tasks = [t for t in tasks if t["id"] in want]
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M")
    out.mkdir(parents=True, exist_ok=True)
    report = {"label": a.label, "started": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
              "task_set_version": spec["version"], "max_attempts": a.max_attempts or 3, "routing": a.routing,
              "cloud_down_drill": a.cloud_down, "repeats": []}
    for r in range(1, a.repeats + 1):
        _configure(f"eval-{a.label}-{stamp}-r{r}", a.max_attempts, a.routing, a.cloud_down)
        from querypilot.config import get_settings, speedup_threshold
        from querypilot.memory import store
        from querypilot.rag import retriever
        store.migrate()
        retriever.load_snapshot(18)
        s = get_settings()
        report.update(model=s.nim_model, threshold=speedup_threshold(), llm_rpm=s.llm_rpm,
                      local_model=s.local_model if a.routing != "cloud" else None)
        rows = []
        phases = ["cold", "warm"] if a.warm else ["cold"]
        for phase in phases:
            for t in tasks:
                print(f"[repeat {r}/{a.repeats} {phase}] {t['id']} ...", flush=True)
                row = run_task(t, phase)
                rows.append(row)
                print(f"    {row.get('status')} success={row.get('success')} attempts={row.get('attempts')} "
                      f"speedup={row.get('speedup')} tokens={row.get('prompt_tokens', 0) + row.get('completion_tokens', 0)} "
                      f"wall={row.get('wall_s')}s cloud/local calls={row.get('cloud_calls')}/{row.get('local_calls')} "
                      f"{row.get('error') or ''}", flush=True)
        summ = {ph: summarize([x for x in rows if x["phase"] == ph]) for ph in phases}
        report["repeats"].append({"repeat": r, "namespace": s.memory_namespace, "rows": rows, "summary": summ})
        (out / f"{a.label}_{stamp}.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
        print(json.dumps(summ, indent=1, default=str), flush=True)
    agg = {}
    for ph in report["repeats"][0]["summary"]:
        for k in ("success_rate", "first_try_success_rate", "median_speedup", "mean_attempts", "refetch_rate",
                  "mean_tokens_per_task", "mean_llm_calls_per_task", "wall_p50_s", "wall_p95_s",
                  "mean_cloud_tokens_per_task", "mean_local_tokens_per_task", "local_call_share"):
            vals = [rep["summary"][ph][k] for rep in report["repeats"] if rep["summary"][ph].get(k) is not None]
            if vals:
                agg[f"{ph}.{k}"] = {"mean": round(statistics.mean(vals), 3),
                                    "sd": round(statistics.stdev(vals), 3) if len(vals) > 1 else 0.0,
                                    "min": min(vals), "max": max(vals), "n": len(vals)}
    report["aggregate"] = agg
    report["finished"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    (out / f"{a.label}_{stamp}.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(json.dumps(agg, indent=1))


if __name__ == "__main__":
    main()
