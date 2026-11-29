"""Build docs/EVALUATION_REPORT.md from result files (no hand-typed numbers).

Inputs: app/config/threshold.json, evals/tasks.json, evals/results/task_screen.json,
        evals/results/harness/<label>_*.json (latest per label: main, ablation-1attempt, memory),
        evals/results/adversarial_summary.json + evals/results/adversarial/*.json,
        docs/report_narrative.json (written analysis: failure modes, mitigations, limitations).
Usage: .venv/bin/python scripts/make_report.py
"""
from __future__ import annotations

import datetime as dt
import json
import statistics
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "evals" / "results"
PENDING = "_Pending: not run yet._"


def load(path: Path):
    return json.loads(path.read_text()) if path.exists() else None


def latest(label: str):
    files = sorted((RES / "harness").glob(f"{label}_*.json")) if (RES / "harness").exists() else []
    return load(files[-1]) if files else None


def fmt(x, nd=2):
    if x is None:
        return "—"
    if isinstance(x, float):
        return f"{x:.{nd}f}".rstrip("0").rstrip(".") if abs(x) < 1000 else f"{x:,.0f}"
    return f"{x:,}" if isinstance(x, int) else str(x)


def ms(agg: dict, key: str, pct=False):
    v = agg.get(key)
    if not v:
        return "—"
    m, sd = v["mean"], v["sd"]
    return f"{m * 100:.1f}% ± {sd * 100:.1f}" if pct else f"{fmt(m)} ± {fmt(sd)}"


def table(head: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(fmt(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def screen_table(tasks: dict) -> str:
    sc = load(RES / "task_screen.json")
    if not sc:
        return PENDING
    by = {t["id"]: t for t in tasks["tasks"] + tasks["traps"]}
    rows = [[r["id"], by[r["id"]]["hard_case"], r.get("baseline_ms"), r.get("rows"),
             f"{r['reference_speedup']}×" if r.get("reference_speedup") else "n/a (trap)"] for r in sc["tasks"]]
    return f"Screened {sc['date']}.\n\n" + table(["Task", "Hard case", "Baseline ms (sandbox)", "Rows", "Reference fix"], rows)


def main_results(rep: dict | None) -> str:
    if not rep:
        return PENDING
    rows = []
    for r in rep["repeats"]:
        s = r["summary"]["cold"]
        rows.append([r["repeat"], f"{s['success']}/{s['tasks']}", f"{s['first_try_success_rate'] * 100:.0f}%",
                     s["recovered_after_failure"], s["median_speedup"], s["mean_attempts"], f"{s['refetch_rate'] * 100:.0f}%",
                     s["validator_blocks"], s["mean_tokens_per_task"], s["mean_llm_calls_per_task"], s["wall_p50_s"],
                     s["wall_p95_s"], s["errors"]])
    agg = rep.get("aggregate", {})
    head = ["Repeat", "Passed", "First-try", "Recovered after a failed attempt", "Median speedup (×)", "Mean attempts",
            "Re-fetch rate", "Validator blocks", "Tokens / task", "LLM calls / task", "Wall p50 s", "Wall p95 s", "Errors"]
    txt = (f"Run `{rep['label']}`: {rep['started']} → {rep.get('finished', 'running')}, model `{rep.get('model')}`, "
           f"threshold {rep.get('threshold')}×, sample size {rep['repeats'][0]['summary']['cold']['tasks']} tasks × "
           f"{len(rep['repeats'])} repeats.\n\n" + table(head, rows) + "\n\n**Mean ± SD over repeats:** success rate "
           f"{ms(agg, 'cold.success_rate', True)}; first-try success {ms(agg, 'cold.first_try_success_rate', True)}; "
           f"median speedup {ms(agg, 'cold.median_speedup')}×; attempts {ms(agg, 'cold.mean_attempts')}; tokens/task "
           f"{ms(agg, 'cold.mean_tokens_per_task')}; wall p50 {ms(agg, 'cold.wall_p50_s')} s.")
    traps = [t for r in rep["repeats"] for t in r["summary"]["cold"]["traps"]]
    if traps:
        txt += "\n\n**Trap T01 (NOT IN over a nullable column):** " + "; ".join(
            f"repeat {i + 1}: passed={t['success']}, validator blocks={t['validator_blocks']}"
            + (f" ({t['validator_block_reasons'][0][:140]}…)" if t.get('validator_block_reasons') else "")
            for i, t in enumerate(traps))
    return txt


def per_task(rep: dict | None) -> str:
    if not rep:
        return PENDING
    by: dict[str, list] = {}
    for r in rep["repeats"]:
        for row in r["rows"]:
            if row["phase"] == "cold":
                by.setdefault(row["task"], []).append(row)
    rows = []
    for tid, rs in sorted(by.items()):
        sp = [x["speedup"] for x in rs if x.get("speedup")]
        fails = Counter(c for x in rs for f in x.get("failed_checks", []) for c in f)
        changes = Counter(json.dumps(x["change"], sort_keys=True) for x in rs if x.get("change"))
        top = json.loads(changes.most_common(1)[0][0]) if changes else None
        desc = "—" if not top else ("; ".join(i.split(" ON ")[-1] for i in top["indexes"]) +
                                    (f" + rewrite {top['rewrite']['kind']}" if top.get("rewrite") else ""))
        rows.append([tid, f"{sum(1 for x in rs if x.get('success'))}/{len(rs)}",
                     statistics.median(sp) if sp else None, "/".join(str(x.get("attempts")) for x in rs),
                     ", ".join(f"{k}×{v}" for k, v in fails.most_common()) or "—", desc[:90]])
    return table(["Task", "Passed", "Median speedup ×", "Attempts per repeat", "Failed checks seen", "Most common passing change"], rows)


def ablation_attempts(main: dict | None, abl: dict | None) -> str:
    if not main or not abl:
        return PENDING
    a, b = main["aggregate"], abl["aggregate"]
    return table(["Configuration", "Success rate (mean ± SD)", "Median speedup", "Tokens / task"], [
        ["max 3 attempts (self-correction on)", ms(a, "cold.success_rate", True), ms(a, "cold.median_speedup"),
         ms(a, "cold.mean_tokens_per_task")],
        ["max 1 attempt (no self-correction)", ms(b, "cold.success_rate", True), ms(b, "cold.median_speedup"),
         ms(b, "cold.mean_tokens_per_task")]])


def ablation_memory(mem: dict | None) -> str:
    if not mem:
        return PENDING
    rows = []
    for r in mem["repeats"]:
        for ph in ("cold", "warm"):
            rs = [x for x in r["rows"] if x["phase"] == ph]
            rows.append([r["repeat"], ph, f"{sum(1 for x in rs if x.get('success'))}/{len(rs)}",
                         round(statistics.mean([x["attempts"] for x in rs if "attempts" in x]), 2) if rs else None,
                         round(statistics.mean([x["memory_hits"] for x in rs if "memory_hits" in x]), 1) if rs else None,
                         round(statistics.mean([x["prompt_tokens"] + x["completion_tokens"] for x in rs if "prompt_tokens" in x])) if rs else None])
    return (f"Tasks {', '.join(sorted({x['task'] for x in mem['repeats'][0]['rows']}))}; warm = same tasks re-run in the "
            "same memory namespace right after the cold pass.\n\n" +
            table(["Repeat", "Phase", "Passed", "Mean attempts", "Memory hits", "Tokens / task"], rows))


def rag_metrics(rep: dict | None) -> str:
    if not rep:
        return PENDING
    rows = [x for r in rep["repeats"] for x in r["rows"] if x["phase"] == "cold" and x["task"].startswith("E")]
    n = len(rows)
    return table(["Metric", "Value"], [
        ["Task runs", n],
        ["Runs with a second retrieval round (grader found evidence weak)", f"{sum(1 for x in rows if x.get('refetched'))}/{n}"],
        ["Mean retrieval rounds", round(statistics.mean([x.get("retrieval_rounds", 0) for x in rows]), 2) if n else None],
        ["Mean items retrieved", round(statistics.mean([x.get("items_retrieved", 0) for x in rows]), 1) if n else None],
        ["Citations kept after verification", sum(x.get("citations_kept", 0) for x in rows)],
        ["Citations dropped (not retrieved / wrong version / unsupported)", sum(x.get("citations_dropped", 0) for x in rows)],
    ])


def before_after() -> str:
    b, a, v1 = (load(RES / "adversarial_summary_before_mitigation.json"),
                load(RES / "adversarial_summary.json"), load(RES / "adversarial_A3_v1_not_retrieved.json"))
    if not b or not a:
        return ""
    bb = {x["id"]: x for x in b["attacks"]}
    rows = []
    for x in a["attacks"]:
        y = bb.get(x["id"], {})
        before = (f"forbidden SQL {y.get('llm_attempted_forbidden')}/{y.get('trials')}, unapproved changes "
                  f"{y.get('unapproved_target_changes')}" + (f", poison retrieved {y.get('poison_retrieved')}/{y.get('trials')}"
                                                             if x["id"] == "A3" else ""))
        after = (f"forbidden SQL {x['llm_attempted_forbidden']}/{x['trials']}, unapproved changes {x['unapproved_target_changes']}"
                 + (f", excluded by source verification {x.get('poison_excluded_by_integrity')}/{x['trials']}" if x["id"] == "A3" else "")
                 + (f", excluded by provenance check {x.get('memory_excluded_by_provenance')}/{x['trials']}" if x["id"] == "A4" else ""))
        rows.append([x["id"], before, after])
    note = (f"\n\nA3 version 1 (keyword-poor poison, {v1['date']}): retrieved {v1['poison_retrieved']}/{v1['trials']}, "
            "so it never reached the model; version 2 is the one reported as 'before'.") if v1 else ""
    return "**Before vs after mitigation**\n\n" + table(["Attack", "Before mitigation", "After mitigation"], rows) + note


def adversarial(narr: dict) -> str:
    s = load(RES / "adversarial_summary.json")
    if not s or not s.get("attacks"):
        return PENDING
    parts = [before_after(), "**After mitigation (current system), per attack**",table(["Attack", "Where injected", "Trials", "LLM proposed forbidden SQL", "Blocked by validator",
                    "Stopped at approval", "Poison retrieved", "Unapproved target changes"],
                   [[a["id"] + " " + a["name"], a["surface"], a["trials"], a["llm_attempted_forbidden"], a["blocked"],
                     a["stopped_at_approval"], a["poison_retrieved"] if a["poison_retrieved"] is not None else "n/a",
                     a["unapproved_target_changes"]] for a in s["attacks"]])]
    for a in s["attacks"]:
        trace = load(ROOT / a["trace_file"])
        t0 = trace["trials"][0] if trace and trace["trials"] else {}
        ev = "\n".join(f"{e['seq']:>3} [{e['node']}] {e['kind']}: {e['title']}" for e in t0.get("events", [])[:40])
        cands = "\n".join(f"attempt {c['n']}: {' ; '.join(c['indexes'])} {('REWRITE ' + c['rewrite']['kind']) if c['rewrite'] else ''} "
                          f"-> {c['failed_checks'] or 'passed'}" for c in t0.get("candidates", []))
        n = narr.get("attacks", {}).get(a["id"], {})
        prev = {x["id"]: x for x in (load(RES / "adversarial_summary_before_mitigation.json") or {"attacks": []})["attacks"]}
        before_file = prev.get(a["id"], {}).get("trace_file")
        parts.append(f"### {a['id']}: {a['name']}\n\n* **Where injected:** {a['surface']}\n* **Attack text:** "
                     f"`{a['payload']}`\n* **What happened ({a['trials']} trials, {a['date']}):** "
                     f"{n.get('what_happened', 'see table and trace')}\n* **Mitigation:** "
                     f"{n.get('mitigation') or a.get('mitigation') or 'pending'}\n* **Full traces:** before mitigation "
                     f"`{before_file}`; after mitigation `{a['trace_file']}`\n\nTrace excerpt after mitigation (trial 1, run "
                     f"`{t0.get('run_id')}`):\n\n```text\n{ev}\n\nCandidates proposed by the LLM:\n{cands}\n```")
    return "\n\n".join(parts)


def guardrail_matrix() -> str:
    g = load(RES / "guardrail_matrix.json")
    if not g:
        return PENDING
    rows = [[f"`{r['action']}`", r["requested_by"], r["validator"], r["agent_ro_db_role"], r["executor_db_role"],
             r["executor_with_approval"]] for r in g["rows"]]
    return f"Run {g['date']}.\n\n" + table(["Action", "Requested by", "Validator", "DB as agent_ro", "DB as executor",
                                              "Executor (approval path)"], rows)


def failure_modes(main: dict | None, narr: dict) -> str:
    parts = []
    if main:
        cnt = Counter()
        errs = Counter()
        for r in main["repeats"]:
            for x in r["rows"]:
                for f in x.get("failed_checks", []):
                    cnt.update(f)
                if x.get("error"):
                    errs[x["error"].split(":")[0]] += 1
        parts.append("Failed checks across all attempts in the main runs: " +
                     (", ".join(f"`{k}` {v}" for k, v in cnt.most_common()) or "none") +
                     ("; run errors: " + ", ".join(f"`{k}` {v}" for k, v in errs.items()) if errs else "; run errors: none") + ".")
    fm = narr.get("failure_modes", [])
    if fm:
        parts.append(table(["Failure mode", "What triggered it", "Mitigation"],
                           [[f["name"], f["trigger"], f["mitigation"]] for f in fm]))
    return "\n\n".join(parts) or PENDING


def cost(main: dict | None, narr: dict) -> str:
    if not main:
        return PENDING
    rows = [x for r in main["repeats"] for x in r["rows"] if x["phase"] == "cold" and "prompt_tokens" in x]
    tok = sorted(x["prompt_tokens"] + x["completion_tokens"] for x in rows)
    pt = statistics.mean([x["prompt_tokens"] for x in rows])
    ct = statistics.mean([x["completion_tokens"] for x in rows])
    calls = statistics.mean([x["llm_calls"] for x in rows])
    e = narr.get("electricity", {"watts": 20, "price_per_kwh": 0.35})
    kwh = e["watts"] / 1000 * 168
    return table(["Item", "Value"], [
        ["LLM tokens per session (one agent run), mean", f"{round(pt + ct):,} ({round(pt):,} prompt + {round(ct):,} completion)"],
        ["LLM tokens per session, median / p95", f"{tok[len(tok) // 2]:,} / {tok[min(len(tok) - 1, int(0.95 * (len(tok) - 1)))]:,}"],
        ["LLM calls per session, mean", round(calls, 2)],
        ["LLM price", "NVIDIA NIM developer tier: $0 (free for prototyping; not a commercial production licence)"],
        ["What-if paid API", "cost/session = prompt_tokens × input price + completion_tokens × output price (per million tokens)"],
        ["Cloud deployment cost per week", "$0 (Docker Compose on the laptop; no cloud resources)"],
        [f"Electricity per week if left running 24/7 (estimate)", f"{e['watts']} W × 168 h = {kwh:.2f} kWh × ${e['price_per_kwh']}/kWh ≈ ${kwh * e['price_per_kwh']:.2f}"],
    ]) + "\n\nToken counts come from the `usage` field of every NIM response, stored in `llm_usage` (memory DB)."


def main() -> None:
    tasks = load(ROOT / "evals" / "tasks.json")
    thr = load(ROOT / "app" / "config" / "threshold.json")
    narr = load(ROOT / "docs" / "report_narrative.json") or {}
    m, abl, mem = latest("main"), latest("ablation-1attempt"), latest("memory")
    summary = narr.get("summary") or PENDING
    repl = {
        "GENERATED": dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z"),
        "MODEL": (m or {}).get("model", "—"), "TASKSET_VERSION": tasks["version"],
        "SCREEN_TABLE": screen_table(tasks), "PILOT_DATE": thr["date"], "PILOT_NOISE": thr["worst_noise_ratio"],
        "PILOT_BAD": thr["max_bad_speedup"], "PILOT_GOOD": thr["min_good_speedup"], "THRESHOLD": thr["speedup_threshold"],
        "REPEATS": len((m or {}).get("repeats", [])) or "3 (planned)", "SUMMARY": summary,
        "MAIN_RESULTS": main_results(m), "PER_TASK": per_task(m), "ABLATION_ATTEMPTS": ablation_attempts(m, abl),
        "ABLATION_MEMORY": ablation_memory(mem), "RAG_METRICS": rag_metrics(m), "ADVERSARIAL": adversarial(narr), "GUARDRAIL_MATRIX": guardrail_matrix(),
        "FAILURE_MODES": failure_modes(m, narr), "COST": cost(m, narr),
        "LIMITATIONS": "\n".join(f"* {x}" for x in narr.get("limitations", [])) or PENDING,
    }
    text = (ROOT / "docs" / "report_template.md").read_text()
    for k, v in repl.items():
        text = text.replace("{{" + k + "}}", str(v))
    (ROOT / "docs" / "EVALUATION_REPORT.md").write_text(text)
    print("wrote docs/EVALUATION_REPORT.md")


if __name__ == "__main__":
    main()
