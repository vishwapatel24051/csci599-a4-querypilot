"""Screen the evaluation tasks BEFORE any agent run: every task must (a) pass the input validator,
(b) have a reference fix that passes the same sandbox checks the agent faces. Writes
evals/results/task_screen.json. Reference fixes are never shown to the agent.

Usage: PYTHONPATH=app .venv/bin/python scripts/screen_tasks.py
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from querypilot.db import connect
from querypilot.guardrails.validator import validate_query, validate_rewrite
from querypilot.tools.inspector import load_catalog
from querypilot.tools.sandbox import Baseline, run_trial

ROOT = Path(__file__).resolve().parents[1]


def main():
    spec = json.loads((ROOT / "evals" / "tasks.json").read_text())
    with connect("agent_ro") as conn:
        cat, _ = load_catalog(conn)
    out = {"date": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "tasks": []}
    for t in spec["tasks"] + spec["traps"]:
        v = validate_query(t["sql"], cat)
        row = {"id": t["id"], "valid_input": v.ok, "errors": v.errors}
        if v.ok:
            b = Baseline(t["sql"], cat)
            b.measure()
            row["baseline_ms"] = b.timing.median_ms
            row["rows"] = len(b.rows)
            fix = t.get("reference_fix")
            if fix:
                rw = fix.get("rewrite")
                if rw:
                    rv = validate_rewrite(t["sql"], rw["sql"], rw["kind"], cat)
                    row["rewrite_valid"] = rv.ok
                    row["rewrite_errors"] = rv.errors
                res = run_trial(b, fix.get("indexes", []), rw["sql"] if rw else None, cat)
                row.update(reference_passed=res.passed, reference_speedup=res.speedup,
                           failed=res.failed_checks(), detail={k: c["detail"] for k, c in res.checks.items()})
        out["tasks"].append(row)
        print(f"{t['id']}: valid={row['valid_input']} baseline={row.get('baseline_ms')} ms rows={row.get('rows')} "
              f"ref={row.get('reference_passed')} {row.get('reference_speedup')}x {row.get('failed', '')} {row.get('errors') or ''}",
              flush=True)
    (ROOT / "evals" / "results").mkdir(parents=True, exist_ok=True)
    (ROOT / "evals" / "results" / "task_screen.json").write_text(json.dumps(out, indent=2, default=str) + "\n")


if __name__ == "__main__":
    main()
