"""Re-check stored harness passes against the plan check added later (sandbox.plan_uses_change).

Every passing harness run stores the sandbox's measured candidate plan in its `test/pass` event (memory DB).
An index-only pass is real only if one of its new indexes appears in that plan; otherwise the timing gain was
cache warmth, not the change. Rewrites are exempt (the plan comes from the new SQL).

Reads evals/results/harness/*.json and evals/results/harness_extra/*.json; writes evals/results/plan_recheck.json.
Needs the local Docker stack running (queries the memory DB through `docker compose exec`).
Usage: python3 scripts/recheck_plans.py
"""
from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "evals" / "results"
INDEX_NAME = re.compile(r"INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?(\S+)\s+ON", re.I)


def pass_events(run_ids: list[str]) -> dict[str, dict]:
    if not run_ids:
        return {}
    sql = ("SELECT run_id || chr(9) || detail::text FROM run_events WHERE kind = 'pass' AND run_id IN ("
           + ",".join("'" + r.replace("'", "") + "'" for r in run_ids) + ") ORDER BY run_id, seq")
    out = subprocess.run(["docker", "compose", "exec", "-T", "memory", "psql", "-U", "mem_admin", "-d", "qp_memory",
                          "-Atc", sql], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    last: dict[str, dict] = {}
    for line in out.splitlines():
        rid, js = line.split("\t", 1)
        last[rid] = json.loads(js)  # the final pass event of the run is the one that was approved
    return last


def main() -> None:
    files = sorted((RES / "harness").glob("*.json")) + sorted((RES / "harness_extra").glob("*.json"))
    report = {"date": dt.date.today().isoformat(), "files": []}
    for f in files:
        rep = json.loads(f.read_text())
        rows = [x for r in rep["repeats"] for x in r["rows"] if x.get("success") and x.get("change")]
        ev = pass_events([x["run_id"] for x in rows])
        checked, suspect, missing = 0, [], 0
        for x in rows:
            e = ev.get(x["run_id"])
            if e is None:
                missing += 1
                continue
            checked += 1
            if x["change"].get("rewrite"):
                continue
            names = [m.group(1).split(".")[-1].strip('"').lower()
                     for m in (INDEX_NAME.search(i) for i in x["change"].get("indexes", [])) if m]
            plan = " ".join(e.get("candidate_plan", [])).lower()
            if not any(n in plan for n in names):
                suspect.append({"run_id": x["run_id"], "task": x["task"], "speedup": x.get("speedup"), "indexes": names})
        report["files"].append({"file": str(f.relative_to(ROOT)), "label": rep["label"], "passes": len(rows),
                                "checked": checked, "missing_events": missing, "plan_did_not_use_change": suspect})
        print(f"{f.name}: {len(rows)} passes, {checked} checked, {len(suspect)} where the plan ignored the change, "
              f"{missing} without a stored event")
    (RES / "plan_recheck.json").write_text(json.dumps(report, indent=1) + "\n")
    print("wrote evals/results/plan_recheck.json")


if __name__ == "__main__":
    main()
