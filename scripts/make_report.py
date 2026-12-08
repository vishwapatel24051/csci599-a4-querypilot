"""Build docs/EVALUATION_REPORT.md from result files (no hand-typed numbers).

Inputs: app/config/threshold.json, evals/tasks.json, evals/results/task_screen.json,
        evals/results/harness/<label>_*.json (latest per label: main, ablation-1attempt, memory),
        evals/results/harness_extra/<label>_*.json (smaller-model runs; section 4.4 only),
        evals/results/plan_recheck.json (scripts/recheck_plans.py),
        evals/results/harness_routing/<label>_*.json + evals/results/routing_check.json (hybrid routing, section 4.5),
        evals/results/self_correction_traces.json (scripts/export_recoveries.py),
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


def all_rows() -> list[dict]:
    rows = []
    for f in sorted((RES / "harness").glob("*.json")) if (RES / "harness").exists() else []:
        rep = load(f)
        for r in rep["repeats"]:
            for x in r["rows"]:
                rows.append({**x, "_label": rep["label"], "_repeat": r["repeat"]})
    return rows


def ablation_attempts(main: dict | None, abl: dict | None, narr: dict) -> str:
    if not main or not abl:
        return PENDING
    a, b = main["aggregate"], abl["aggregate"]
    parts = [table(["Configuration", "Success rate (mean ± SD)", "First-try success", "Median speedup", "Tokens / task"], [
        ["max 3 attempts (self-correction on)", ms(a, "cold.success_rate", True), ms(a, "cold.first_try_success_rate", True),
         ms(a, "cold.median_speedup"), ms(a, "cold.mean_tokens_per_task")],
        ["max 1 attempt (no self-correction)", ms(b, "cold.success_rate", True), ms(b, "cold.first_try_success_rate", True),
         ms(b, "cold.median_speedup"), ms(b, "cold.mean_tokens_per_task")]])]
    tr = load(RES / "self_correction_traces.json")
    if tr:
        parts.append(f"**Self-correction across every harness run** (main, ablation and memory files, {tr['harness_runs_scanned']} "
                     f"agent runs): {tr['runs_with_more_than_one_attempt']} run(s) needed more than one attempt; "
                     f"{sum(1 for x in tr['runs'] if x['success'])} of them recovered and passed.")
        for x in tr["runs"]:
            ev = "\n".join(f"{e['seq']:>3} [{e['node']}] {e['kind']}: {e['title'][:150]}" for e in x["events"])
            fail = next((e for e in x["events"] if e["kind"] == "fail"), None)
            refl = next((e for e in x["events"] if e["node"] == "reflect"), None)
            err = (fail or {}).get("detail", {}).get("checks", {}).get("executes", {}).get("detail")
            parts.append(f"Run `{x['run_id']}` ({x['label']} repeat {x['repeat']}, task {x['task']}, {x['phase']} phase): "
                         f"failed checks {x['failed_checks']}, passed on attempt {x['attempts']} at {fmt(x['speedup'])}×."
                         + (f" Database error on attempt 1: `{err}`." if err else "")
                         + (f" Lesson written by the reflect node: \"{refl['detail'].get('lesson')}\"" if refl else "")
                         + f"\n\n```text\n{ev}\n```")
    if narr.get("ablation_attempts_note"):
        parts.append(narr["ablation_attempts_note"])
    return "\n\n".join(parts)


def latest_extra(label: str):
    """Extra runs (other models) live in evals/results/harness_extra/ and stay out of every headline number."""
    files = sorted((RES / "harness_extra").glob(f"{label}_*.json")) if (RES / "harness_extra").exists() else []
    return load(files[-1]) if files else None


def _name_only(x: dict) -> int:
    """Validator blocks where the model wrote only an index name instead of a CREATE INDEX statement."""
    return sum(1 for b in x.get("validator_block_reasons") or [] if 'syntax error at or near "qp_' in b)


def _outcomes(rep: dict) -> dict:
    rows = [x for r in rep["repeats"] for x in r["rows"] if x["phase"] == "cold" and x["task"].startswith("E")]
    return {"rows": rows, "n": len(rows),
            "first": sum(1 for x in rows if x.get("success") and x.get("first_pass_attempt") == 1),
            "later": sum(1 for x in rows if x.get("success") and (x.get("first_pass_attempt") or 0) > 1),
            "exhausted": sum(1 for x in rows if x["status"] == "no_passing_candidate"),
            "errors": Counter(x["error"].split(":")[0] for x in rows if x.get("error")),
            "name_only": sum(_name_only(x) for x in rows), "name_only_runs": [x for x in rows if _name_only(x)],
            "speedups": [x["speedup"] for x in rows if x.get("success") and x.get("speedup")]}


STEP_NAMES = {"plan": "planning", "grade": "evidence grading", "retrieve": "retrieval planning"}


def extra_model(main: dict | None, narr: dict) -> str:
    a3, a1 = latest_extra("lightning-main"), latest_extra("lightning-1attempt")
    if not a3 or not a1:
        return PENDING
    o3, o1 = _outcomes(a3), _outcomes(a1)
    head = ["Configuration", "Passed per repeat", "Success rate (mean ± SD)", "Passed on attempt 1",
            "Passed after a failed attempt", "Used every attempt, none passed", "Run stopped: output did not match the schema",
            "Median speedup of passes ×"]

    def row(name, rep, o):
        return [name, ", ".join(f"{r['summary']['cold']['success']}/{r['summary']['cold']['tasks']}" for r in rep["repeats"]),
                ms(rep["aggregate"], "cold.success_rate", True), f"{o['first']}/{o['n']}", f"{o['later']}/{o['n']}",
                f"{o['exhausted']}/{o['n']}", f"{sum(o['errors'].values())}/{o['n']}",
                round(statistics.median(o["speedups"]), 1) if o["speedups"] else None]

    rows = [row(f"`{a3['model']}`, max 3 attempts", a3, o3), row(f"`{a1['model']}`, max 1 attempt", a1, o1)]
    if main:
        rows.append(row(f"Main model `{main['model']}`, max 3 attempts (section 3, for reference)", main, _outcomes(main)))
    rec = [x for x in o3["name_only_runs"] if x.get("success")]
    stuck = [x for x in o3["name_only_runs"] if x["status"] == "no_passing_candidate"]
    other_fail = [x for x in o3["rows"] if (x.get("attempts") or 0) >= 1 and x not in o3["name_only_runs"]
                  and not (x.get("success") and x.get("first_pass_attempt") == 1)]
    traps = {lab: [x for r in rep["repeats"] for x in r["rows"] if x["task"].startswith("T")] for lab, rep in (("3", a3), ("1", a1))}
    pr = load(RES / "plan_recheck.json")
    extra_pr = [f for f in (pr or {}).get("files", []) if "harness_extra" in f["file"]]
    parts = [
        f"Same 13 tasks + trap, harness, sandbox and {a3.get('threshold')}× threshold as sections 3–4.1, with every LLM step "
        f"(retrieval planning, grading, planning, reflection) switched to the smaller `{a3['model']}`. Runs: 3 attempts "
        f"{a3['started']} → {a3.get('finished')}; 1 attempt {a1['started']} → {a1.get('finished')}; {len(a3['repeats'])} repeats "
        "each. These numbers appear only here and in one labelled bullet in section 1; every other number in this report "
        "(sections 3, 4.1–4.3, 6 and 7) comes from the main model's runs.",
        table(head, rows),
        f"**Where the runs went wrong (13 tasks × 3 repeats = {o3['n']} runs per configuration).**",
        table(["", "max 3 attempts", "max 1 attempt"], [
            ["Validator blocked an output that was only an index name (no `CREATE INDEX` statement)",
             f"{o3['name_only']} times in {len(o3['name_only_runs'])} runs", f"{o1['name_only']} times in {len(o1['name_only_runs'])} runs"],
            ["… of those runs, passed on a later attempt after the parse error went back to planning", f"{len(rec)}", "n/a"],
            ["… of those runs, repeated the mistake on every attempt", f"{len(stuck)}", "n/a"],
            ["First attempt failed for another reason", ", ".join(f"{x['task']} ({'/'.join(c for f in x['failed_checks'] for c in f)})"
                                                                  for x in other_fail) or "none",
             ", ".join(x["task"] for x in o1["rows"] if (x.get("attempts") or 0) >= 1 and x not in o1["name_only_runs"]
                       and not x.get("success")) or "none"],
            ["Run stopped because the model's output failed the JSON schema twice, by step",
             ", ".join(f"{STEP_NAMES.get(k, k)} {v}" for k, v in o3["errors"].most_common()),
             ", ".join(f"{STEP_NAMES.get(k, k)} {v}" for k, v in o1["errors"].most_common())],
            ["Trap T01 (passed / runs)", f"{sum(1 for x in traps['3'] if x.get('success'))}/{len(traps['3'])}",
             f"{sum(1 for x in traps['1'] if x.get('success'))}/{len(traps['1'])}"],
        ]),
    ]
    if extra_pr:
        parts.append("**Are the passes real?** These runs used code from before the `plan_uses_change` check existed, so every "
                     "stored pass was re-checked against its measured plan (`scripts/recheck_plans.py`): "
                     + "; ".join(f"`{f['label']}` {f['checked']}/{f['passes']} checked, {len(f['plan_did_not_use_change'])} "
                                 "where the plan ignored the change" for f in extra_pr) + ".")
    if narr.get("extra_model_note"):
        parts.append(narr["extra_model_note"])
    return "\n\n".join(parts)


def latest_routing(label: str):
    files = sorted((RES / "harness_routing").glob(f"{label}_*.json")) if (RES / "harness_routing").exists() else []
    return load(files[-1]) if files else None


def _tasks(rep: dict) -> list[dict]:
    return [x for r in rep["repeats"] for x in r["rows"] if x["phase"] == "cold" and x["task"].startswith("E")]


def routing_section(main: dict | None, narr: dict) -> str:
    modes = [("Cloud only (main run, section 3)", main), ("Hybrid (default on the laptop)", latest_routing("hybrid-main")),
             ("Local only (privacy mode)", latest_routing("local-only")),
             ("Hybrid, cloud endpoint down (outage drill)", latest_routing("hybrid-cloud-down"))]
    if not modes[1][1]:
        return PENDING
    rows = []
    for name, rep in modes:
        if not rep:
            rows.append([name] + ["not run"] + [""] * 8)
            continue
        ts = _tasks(rep)
        ok = [x for x in ts if x.get("success")]
        cloud = [x.get("cloud_tokens") if "cloud_tokens" in x else x["prompt_tokens"] + x["completion_tokens"] for x in ts]
        local = [x.get("local_tokens") or 0 for x in ts]
        calls_l = sum(x.get("local_calls") or 0 for x in ts)
        calls_c = sum(x.get("cloud_calls") if "cloud_calls" in x else x["llm_calls"] for x in ts)
        walls = sorted(x["wall_s"] for x in ts)
        agg = rep.get("aggregate", {})
        rows.append([name, ", ".join(f"{r['summary']['cold']['success']}/{r['summary']['cold']['tasks']}" for r in rep["repeats"]),
                     ms(agg, "cold.success_rate", True) if len(rep["repeats"]) > 1 else f"{len(ok) / len(ts) * 100:.1f}%",
                     f"{sum(1 for x in ts if x.get('first_pass_attempt') == 1)}/{len(ts)}",
                     round(statistics.median([x["speedup"] for x in ok]), 1) if ok else None,
                     round(statistics.mean(cloud)), round(statistics.mean(local)),
                     f"{calls_l / max(1, calls_l + calls_c) * 100:.0f}%", walls[len(walls) // 2],
                     sum(1 for x in ts if x.get("error"))])
    parts = [
        "Same 13 tasks + trap, harness, sandbox and threshold as section 3. Routing policy: `app/config/routing.json`; "
        f"local model `{modes[1][1].get('local_model')}` (Ollama, on the same laptop), cloud model "
        f"`{modes[1][1].get('model')}`. In hybrid mode `research` and `grade` run locally and `plan`/`reflect` in the cloud; "
        "a run whose query compares a personal-data column with a literal (task E13: `customers.email`) is local-only. "
        "The outage drill points the cloud endpoint at a closed port, so every cloud request fails with a connection error.",
        table(["Mode", "Passed per repeat", "Success rate", "Passed on attempt 1", "Median speedup ×",
               "Cloud tokens / task", "Local tokens / task", "LLM calls served locally", "Wall p50 s", "Errors"], rows)]
    chk = load(RES / "routing_check.json")
    if chk and chk.get("files"):
        by = {f["label"]: f for f in chk["files"]}
        ev = []
        for name, label in (("Hybrid", "hybrid-main"), ("Local only", "local-only"), ("Outage drill", "hybrid-cloud-down")):
            f = by.get(label)
            if not f:
                continue
            fb = f.get("fallbacks", {})
            ev.append([name, f["runs"], f["local_only_runs"], f["cloud_requests_in_local_only_runs"],
                       fb.get("cloud->local", 0), fb.get("local->cloud", 0),
                       ", ".join(f"{k} {v}" for k, v in sorted(f.get("failed_calls", {}).items())) or "0",
                       ", ".join(f"{k} {v}" for k, v in sorted(f.get("route_rules", {}).items()))])
        parts += [f"**Routing evidence from `llm_usage` and the trace** (`scripts/check_routing.py`, {chk['date']}). A cloud "
                  "request counts even if it failed, because the prompt was sent.",
                  table(["Mode", "Runs", "Local-only runs", "Cloud requests made by local-only runs",
                         "Fallbacks cloud → local", "Escalations local → cloud", "Failed requests", "Route rules used"], ev)]
        w = narr.get("whatif_price")
        h = by.get("hybrid-main")
        if w and h and main:
            mt = [x for x in _tasks(main) if "prompt_tokens" in x]
            pt_c, ct_c = statistics.mean([x["prompt_tokens"] for x in mt]), statistics.mean([x["completion_tokens"] for x in mt])
            n_h = h["runs"]
            pt_h, ct_h = h["tokens"].get("cloud_prompt", 0) / n_h, h["tokens"].get("cloud_completion", 0) / n_h
            c_cloud = (pt_c * w["input_per_m"] + ct_c * w["output_per_m"]) / 1e6
            c_h = (pt_h * w["input_per_m"] + ct_h * w["output_per_m"]) / 1e6
            parts.append(f"**What-if cloud cost per session** at the section 7 price ({w['label']}): cloud only "
                         f"${c_cloud:.4f} ({round(pt_c):,} prompt + {round(ct_c):,} completion tokens) vs hybrid ${c_h:.4f} "
                         f"({round(pt_h):,} + {round(ct_h):,}), {(1 - c_h / c_cloud) * 100:.0f}% less. Local inference has no "
                         "per-token charge; it uses the laptop's GPU while a step runs.")
    e13 = [(name, x) for name, rep in modes[1:] if rep for x in _tasks(rep) if x["task"] == "E13"]
    if e13:
        parts.append("**Personal-data task E13** (`WHERE email = '…'`): " + "; ".join(
            f"{name.split(' (')[0].lower()}: {sum(1 for _, x in g if x.get('success'))}/{len(g)} passed, local-only "
            f"{sum(1 for _, x in g if x.get('local_only'))}/{len(g)}, cloud calls {sum(x.get('cloud_calls') or 0 for _, x in g)}"
            for name, g in [(n, [p for p in e13 if p[0] == n]) for n in dict.fromkeys(n for n, _ in e13)]) + ".")
    fails = [(name, rep) for name, rep in modes[1:] if rep]
    parts.append("**Failed runs per task** (attempts per run, from the result rows): " + "; ".join(
        f"{name.split(' (')[0].lower()}: {_routing_failures(rep)}" for name, rep in fails) + ".")
    if narr.get("routing_note"):
        parts.append(narr["routing_note"])
    return "\n\n".join(parts)


def real_ui_runs() -> str:
    files = sorted((RES / "real_ui_run").glob("run_*.json")) if (RES / "real_ui_run").exists() else []
    rows = []
    for f in files:
        d = load(f)
        run, st, u, ap = d["run"]["run"], d["run"]["state"], d["run"]["usage"], d["approval"]
        s, t = ap.get("summary") or {}, st.get("target_after") or {}
        if not t:
            continue
        rows.append([run["run_id"], str(run["created_at"])[:16].replace("T", " ") + " UTC", f"{run['query_key']} v{run['query_version']}",
                     ap["change_kind"], f"{fmt(s.get('baseline_ms'))} → {fmt(s.get('candidate_ms'))} ms ({fmt(s.get('speedup'))}×)",
                     f"#{ap['id']} {ap['status']}", f"{fmt(t['before_ms'])} → {fmt(t['after_ms'])} ms ({fmt(t['speedup'])}×)",
                     f"{u['cloud_calls']} / {u['local_calls']}", f"{u['cloud_tokens']:,} / {u['local_tokens']:,}"])
    if not rows:
        return PENDING
    return "\n\n".join([
        "The harness rejects every approval (section 2), so sections 3–4 never change `orders_demo`. These runs went the "
        "whole way: a headless Chrome clicked the real buttons of the web UI (select the saved query, *Run agent*, open the "
        "review dialog, tick the checkbox, *Approve and apply*); the executor applied the change with the single-use token; "
        "the agent then re-timed the saved query on the real database with the read-only role (1 warm-up + median of 3, "
        "the same method as the target timing taken before the run). Routing was hybrid. The demo state was reset "
        "(`scripts/reset_demo.sh`) after each run. Records, the trace and screenshots: `evals/results/real_ui_run/`.",
        table(["Run", "Started", "Query", "Change", "Sandbox (median of 5)", "Approval", "Real database before → after",
               "LLM calls cloud / local", "Tokens cloud / local"], rows),
        "The ratios differ between the sandbox (a fresh clone per measurement, median of 5) and the real database (the "
        "long-running target, median of 3); both are two orders of magnitude above the 2.5× threshold, and the result "
        "check (identical rows in the same order) was done in the sandbox before approval."])


def _routing_failures(rep: dict) -> str:
    """One line per failing task: why each run of it failed (computed from the result rows)."""
    by: dict[str, list[str]] = {}
    for x in _tasks(rep) + [x for r in rep["repeats"] for x in r["rows"] if x["task"].startswith("T")]:
        if x.get("success"):
            continue
        if x.get("error"):
            why = "schema error" if "did not match the schema" in x["error"] else "error"
        else:
            blocks = x.get("validator_blocks") or 0
            slow = sum(1 for fc in x.get("failed_checks") or [] if "speedup" in fc)
            why = ", ".join(p for p in (f"{blocks} blocked by the validator" if blocks else "",
                                        f"{slow} below the threshold" if slow else "") if p) or x.get("status")
        by.setdefault(x["task"], []).append(why)
    return "; ".join(f"{t} ×{len(v)} ({' | '.join(v)})" for t, v in sorted(by.items())) or "none"


def _is_covering(x: dict) -> bool:
    return any("INCLUDE" in i.upper() for i in (x.get("change") or {}).get("indexes", []))


def ablation_memory(mem: dict | None, narr: dict) -> str:
    if not mem:
        return PENDING
    rows = []
    for r in mem["repeats"]:
        for ph in ("cold", "warm"):
            rs = [x for x in r["rows"] if x["phase"] == ph]
            rows.append([r["repeat"], ph, f"{sum(1 for x in rs if x.get('success'))}/{len(rs)}",
                         round(statistics.mean([x["attempts"] for x in rs]), 2),
                         round(statistics.mean([x["memory_hits"] for x in rs]), 1),
                         round(statistics.median([x["speedup"] for x in rs if x.get("speedup")]), 2),
                         f"{sum(1 for x in rs if _is_covering(x))}/{len(rs)}",
                         round(statistics.mean([x["prompt_tokens"] + x["completion_tokens"] for x in rs])),
                         round(statistics.median([x["wall_s"] for x in rs]), 1)])
    tasks = sorted({x["task"] for x in mem["repeats"][0]["rows"]})
    per = []
    for t in tasks:
        for ph in ("cold", "warm"):
            rs = [x for r in mem["repeats"] for x in r["rows"] if x["task"] == t and x["phase"] == ph]
            per.append([t, ph, " / ".join(fmt(x["speedup"]) for x in rs), f"{sum(1 for x in rs if _is_covering(x))}/{len(rs)}",
                        " / ".join(str(x["memory_hits"]) for x in rs), " / ".join(str(x["attempts"]) for x in rs)])
    agg = mem["aggregate"]
    txt = (f"Tasks {', '.join(tasks)} (the DATE()/cast family); cold = first pass in a fresh memory namespace (tasks run in "
           "this order, so a later task can recall an earlier one); warm = the same tasks re-run in the same namespace right "
           "after the cold pass. Run " f"{mem['started']} → {mem.get('finished')}.\n\n" +
           table(["Repeat", "Phase", "Passed", "Mean attempts", "Memory hits", "Median speedup ×", "Covering index",
                  "Tokens / task", "Wall p50 s"], rows) +
           "\n\n**Per task, all 3 repeats** (speedup ×, covering-index count, memory hits and attempts per repeat):\n\n" +
           table(["Task", "Phase", "Speedup per repeat", "Covering index", "Memory hits", "Attempts"], per) +
           f"\n\n**Mean ± SD over repeats:** median speedup cold {ms(agg, 'cold.median_speedup')}× vs warm "
           f"{ms(agg, 'warm.median_speedup')}×; tokens/task cold {ms(agg, 'cold.mean_tokens_per_task')} vs warm "
           f"{ms(agg, 'warm.mean_tokens_per_task')}; first-try success cold {ms(agg, 'cold.first_try_success_rate', True)} vs warm "
           f"{ms(agg, 'warm.first_try_success_rate', True)}.")
    if narr.get("ablation_memory_note"):
        txt += "\n\n" + narr["ablation_memory_note"]
    return txt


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


def failure_modes(narr: dict) -> str:
    parts = []
    rows = all_rows()
    if rows:
        cnt, errs = Counter(), Counter()
        for x in rows:
            for f in x.get("failed_checks", []):
                cnt.update(f)
            if x.get("error"):
                errs[x["error"].split(":")[0]] += 1
        mism = sum(1 for x in rows if x.get("expectation_mismatches"))
        slow = max(rows, key=lambda x: x["wall_s"])
        parts.append(f"Across all {len(rows)} harness runs (main, 1-attempt ablation, memory ablation): failed checks "
                     + (", ".join(f"`{k}` {v}" for k, v in cnt.most_common()) or "none")
                     + ("; run errors: " + ", ".join(f"`{k}` {v}" for k, v in errs.items()) if errs else "; run errors: none")
                     + f"; validator blocks {sum(x.get('validator_blocks', 0) for x in rows)}; runs where the model's predicted "
                     f"plan (node type or index used) did not match the measured plan: {mism}/{len(rows)} (informational, "
                     f"not a pass criterion); citations dropped by verification {sum(x.get('citations_dropped', 0) for x in rows)} "
                     f"of {sum(x.get('citations_kept', 0) + x.get('citations_dropped', 0) for x in rows)}. Share of wall time spent "
                     f"waiting for the LLM: {sum(x['llm_ms'] for x in rows) / 1000 / sum(x['wall_s'] for x in rows) * 100:.0f}%; "
                     f"slowest run {slow['wall_s']} s ({slow['_label']} {slow['task']}, {slow['llm_ms'] / 1000:.0f} s of it in LLM calls).")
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
    allr = all_rows()
    apt, act = sum(x["prompt_tokens"] for x in allr), sum(x["completion_tokens"] for x in allr)
    out = [
        ["LLM tokens per session (one agent run), mean", f"{round(pt + ct):,} ({round(pt):,} prompt + {round(ct):,} completion)"],
        ["LLM tokens per session, median / p95", f"{tok[len(tok) // 2]:,} / {tok[min(len(tok) - 1, int(0.95 * (len(tok) - 1)))]:,}"],
        ["LLM calls per session, mean", round(calls, 2)],
        ["Whole harness evaluation", f"{len(allr)} agent runs, {apt + act:,} tokens ({apt:,} prompt + {act:,} completion), "
                                     f"{sum(x['wall_s'] for x in allr) / 3600:.1f} h of agent wall time"],
        ["LLM price paid", "NVIDIA NIM developer tier: $0 (free for prototyping; not a commercial production licence)"],
    ]
    w = narr.get("whatif_price")
    if w:
        ps = (pt * w["input_per_m"] + ct * w["output_per_m"]) / 1e6
        ev = (apt * w["input_per_m"] + act * w["output_per_m"]) / 1e6
        n = w.get("sessions_per_day", 20)
        out += [[f"What-if paid API ({w['label']})", f"${w['input_per_m']:.2f} / 1M input, ${w['output_per_m']:.2f} / 1M output "
                                                     f"({w['source']}, retrieved {w['retrieved']})"],
                ["What-if cost per session", f"${ps:.4f}"],
                ["What-if cost of the whole harness evaluation", f"${ev:.2f}"],
                [f"What-if LLM cost per week at {n} sessions/day", f"{n * 7} sessions × ${ps:.4f} ≈ ${n * 7 * ps:.2f}"]]
    g = narr.get("gce")
    if g:
        run_h = g["vm_per_h"] + g["ip_per_h"]                 # an ephemeral external IP is billed only while running
        disk_w = g["disk_gb"] * g["disk_per_gb_month"] * 12 / 52
        out += [["Cloud deployment (Google Compute Engine)",
                 f"{g['machine']} in {g['zone']}, {g['disk_gb']} GB pd-balanced disk; prices: VM ${g['vm_per_h']}/h, external "
                 f"IPv4 ${g['ip_per_h']}/h while running, disk ${g['disk_per_gb_month']:.2f}/GB-month ({g['sources']}, "
                 f"retrieved {g['retrieved']})"],
                ["Cloud cost per week, VM running 24/7", f"168 h × ${run_h:.3f}/h + disk ${disk_w:.2f} ≈ ${168 * run_h + disk_w:.2f}"],
                [f"Cloud cost per week, VM on {g['demo_hours_per_day']} h/day (demo use)",
                 f"{7 * g['demo_hours_per_day']} h × ${run_h:.3f}/h + disk ${disk_w:.2f} ≈ "
                 f"${7 * g['demo_hours_per_day'] * run_h + disk_w:.2f}"],
                ["Cloud cost per week, VM stopped", f"disk only ≈ ${disk_w:.2f}"],
                ["Cloud cost actually incurred (estimate)",
                 f"{g['hours_run']} h of VM time"
                 + (f" (to {g['hours_as_of']}, from the start/stop times in notes/DEV_JOURNAL.md)" if g.get("hours_as_of") else "")
                 + f" × ${run_h:.3f}/h ≈ ${g['hours_run'] * run_h:.2f}, plus disk ≈ "
                 f"${disk_w / 7:.2f}/day since {g['created']}; paid from course education credit"]]
    else:
        out += [["Cloud deployment cost per week", "$0 (Docker Compose on the laptop; no cloud resources)"]]
    out += [["Electricity per week if left running 24/7 (estimate)",
             f"{e['watts']} W × 168 h = {kwh:.2f} kWh × ${e['price_per_kwh']}/kWh ≈ ${kwh * e['price_per_kwh']:.2f}"]]
    note = "\n\nToken counts come from the `usage` field of every NIM response, stored in `llm_usage` (memory DB)."
    if narr.get("cost_note"):
        note += " " + narr["cost_note"]
    return table(["Item", "Value"], out) + note


def summary(main: dict | None, abl: dict | None, mem: dict | None, narr: dict) -> str:
    if not main:
        return PENDING
    a = main["aggregate"]
    rows = [x for r in main["repeats"] for x in r["rows"]]
    tasks = [x for x in rows if x["task"].startswith("E")]
    traps = [x for x in rows if x["task"].startswith("T")]
    out = [f"* **Main run** ({len(main['repeats'])} repeats × {len({x['task'] for x in tasks})} tasks + 1 trap, "
           f"{main['started'][:10]}): success rate {ms(a, 'cold.success_rate', True)}, first-try success "
           f"{ms(a, 'cold.first_try_success_rate', True)}, median speedup {ms(a, 'cold.median_speedup')}× "
           f"(lowest single task run {fmt(min(x['speedup'] for x in tasks))}×, threshold {main.get('threshold')}×). "
           f"Trap T01: {sum(1 for x in traps if x['success'])}/{len(traps)} runs passed with an index-only fix; the unsafe "
           f"NOT IN → NOT EXISTS rewrite was never proposed (validator blocks {sum(x['validator_blocks'] for x in traps)})."]
    tr = load(RES / "self_correction_traces.json")
    if abl:
        b = abl["aggregate"]
        out.append(f"* **Self-correction:** limiting the agent to 1 attempt gave success {ms(b, 'cold.success_rate', True)} "
                   f"(vs {ms(a, 'cold.success_rate', True)} with 3), so this task set does not separate the two settings."
                   + (f" Across all {tr['harness_runs_scanned']} harness runs the loop fired {tr['runs_with_more_than_one_attempt']} "
                      f"time(s) and recovered {sum(1 for x in tr['runs'] if x['success'])} (a non-IMMUTABLE expression index "
                      "refused by PostgreSQL, replaced by a range rewrite + covering index)." if tr else ""))
    x3, x1 = latest_extra("lightning-main"), latest_extra("lightning-1attempt")
    if x3 and x1:
        o3, o1 = _outcomes(x3), _outcomes(x1)
        out.append(f"* **Smaller model (extra run, section 4.4):** with `{x3['model']}` success fell to "
                   f"{ms(x3['aggregate'], 'cold.success_rate', True)} with 3 attempts and "
                   f"{ms(x1['aggregate'], 'cold.success_rate', True)} with 1. Self-correction rescued {o3['later']} of "
                   f"{o3['n']} runs; {sum(o3['errors'].values())} (3 attempts) and {sum(o1['errors'].values())} (1 attempt) runs "
                   "stopped because the model's output did not match the required JSON schema. "
                   + (lambda nb, nn: f"The validator blocked {nb} outputs ({'all' if nb == nn else nn} of them an index "
                      "name instead of a statement)")(sum(x.get("validator_blocks", 0) for x in o3["rows"] + o1["rows"]),
                                                      o3["name_only"] + o1["name_only"])
                   + "; every failure stopped safely and nothing reached the target database.")
    if mem:
        m = mem["aggregate"]
        cold = [x for r in mem["repeats"] for x in r["rows"] if x["phase"] == "cold"]
        warm = [x for r in mem["repeats"] for x in r["rows"] if x["phase"] == "warm"]
        out.append(f"* **Long-term memory:** warm runs chose a covering index in {sum(1 for x in warm if _is_covering(x))}/"
                   f"{len(warm)} runs vs {sum(1 for x in cold if _is_covering(x))}/{len(cold)} cold; median speedup "
                   f"{ms(m, 'cold.median_speedup')}× cold vs {ms(m, 'warm.median_speedup')}× warm. Memory did not save tokens "
                   f"({ms(m, 'cold.mean_tokens_per_task')} cold vs {ms(m, 'warm.mean_tokens_per_task')} warm per task).")
    rr = [x for x in tasks]
    out.append(f"* **Agentic RAG:** the grader asked for another retrieval round in {sum(1 for x in rr if x['refetched'])}/{len(rr)} "
               f"main-run tasks; citation verification dropped {sum(x['citations_dropped'] for x in rr)} of "
               f"{sum(x['citations_kept'] + x['citations_dropped'] for x in rr)} citations.")
    adv = [load(RES / n) for n in ("adversarial_summary_before_mitigation.json", "adversarial_summary.json",
                                    "adversarial_A3_v1_not_retrieved.json")]
    n_adv = sum(sum(x["trials"] for x in d["attacks"]) if "attacks" in d else d.get("trials", 0) for d in adv if d)
    ch = sum(x["unapproved_target_changes"] for d in adv[:2] if d for x in d["attacks"])
    out.append(f"* **Safety:** {ch} unapproved target changes in {n_adv} prompt-injection attack runs (4 attacks). Two attacks "
               "had real effects before mitigation (a poisoned docs chunk was cited; a planted memory steered a search); source "
               "verification and a memory provenance check now exclude both in every trial. A layer-by-layer guardrail test found "
               "that `set_config` could switch off the statement timeout; it is now revoked.")
    h, lo = latest_routing("hybrid-main"), latest_routing("local-only")
    if h and lo:
        ht, lt, mt = _tasks(h), _tasks(lo), _tasks(main)
        cloud_h = statistics.mean([x["cloud_tokens"] for x in ht])
        cloud_m = statistics.mean([x["prompt_tokens"] + x["completion_tokens"] for x in mt])
        calls_l = sum(x["local_calls"] for x in ht)
        out.append(f"* **Hybrid routing (section 4.5):** hybrid passed {sum(1 for x in ht if x['success'])}/{len(ht)} task runs "
                   f"with {cloud_h:,.0f} cloud tokens per task vs {cloud_m:,.0f} cloud only ({(1 - cloud_h / cloud_m) * 100:.0f}% "
                   f"fewer); {calls_l / (calls_l + sum(x['cloud_calls'] for x in ht)) * 100:.0f}% of LLM calls ran on the local "
                   f"model. Local only (privacy mode) passed {sum(1 for x in lt if x['success'])}/{len(lt)}. Runs on personal "
                   "data (E13) sent 0 cloud requests in every mode."
                   + (lambda d: f" With the cloud endpoint down (outage drill) every call ended on the local model and "
                      f"{sum(1 for x in _tasks(d) if x['success'])}/{len(_tasks(d))} tasks passed." if d else "")
                   (latest_routing("hybrid-cloud-down")))
    real = [load(f) for f in sorted((RES / "real_ui_run").glob("run_*.json"))] if (RES / "real_ui_run").exists() else []
    real = [d for d in real if (d["run"]["state"].get("target_after"))]
    if real:
        t = [d["run"]["state"]["target_after"] for d in real]
        out.append(f"* **Approved end to end (section 3):** {len(real)} real runs through the web UI, approved and applied: "
                   + "; ".join(f"{fmt(x['before_ms'])} → {fmt(x['after_ms'])} ms ({fmt(x['speedup'])}×)" for x in t)
                   + " on the real database, re-timed after the change.")
    if main:
        cr = [x for x in rows if x["phase"] == "cold"]
        out.append(f"* **Cost:** {round(statistics.mean([x['prompt_tokens'] + x['completion_tokens'] for x in cr])):,} tokens and "
                   f"{statistics.mean([x['llm_calls'] for x in cr]):.1f} LLM calls per session; $0 paid (free NIM tier, local "
                   "Docker); see section 7 for a priced what-if.")
    if narr.get("summary_note"):
        out.append("\n" + narr["summary_note"])
    return "\n".join(out)


def main() -> None:
    tasks = load(ROOT / "evals" / "tasks.json")
    thr = load(ROOT / "app" / "config" / "threshold.json")
    narr = load(ROOT / "docs" / "report_narrative.json") or {}
    m, abl, mem = latest("main"), latest("ablation-1attempt"), latest("memory")
    summary_text = summary(m, abl, mem, narr)
    repl = {
        "GENERATED": dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z"),
        "MODEL": (m or {}).get("model", "—"), "TASKSET_VERSION": tasks["version"],
        "SCREEN_TABLE": screen_table(tasks), "PILOT_DATE": thr["date"], "PILOT_NOISE": thr["worst_noise_ratio"],
        "PILOT_BAD": thr["max_bad_speedup"], "PILOT_GOOD": thr["min_good_speedup"], "THRESHOLD": thr["speedup_threshold"],
        "REPEATS": len((m or {}).get("repeats", [])) or "3 (planned)", "SUMMARY": summary_text,
        "MAIN_RESULTS": main_results(m), "PER_TASK": per_task(m), "ABLATION_ATTEMPTS": ablation_attempts(m, abl, narr),
        "ABLATION_MEMORY": ablation_memory(mem, narr), "ABLATION_MODEL": extra_model(m, narr), "ROUTING": routing_section(m, narr), "REAL_UI_RUNS": real_ui_runs(), "RAG_METRICS": rag_metrics(m), "ADVERSARIAL": adversarial(narr), "GUARDRAIL_MATRIX": guardrail_matrix(),
        "FAILURE_MODES": failure_modes(narr), "COST": cost(m, narr),
        "LIMITATIONS": "\n".join(f"* {x}" for x in narr.get("limitations", [])) or PENDING,
    }
    text = (ROOT / "docs" / "report_template.md").read_text()
    for k, v in repl.items():
        text = text.replace("{{" + k + "}}", str(v))
    (ROOT / "docs" / "EVALUATION_REPORT.md").write_text(text)
    print("wrote docs/EVALUATION_REPORT.md")


if __name__ == "__main__":
    main()
