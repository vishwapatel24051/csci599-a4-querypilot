"""Export the full event trace of every harness run that needed more than one attempt.

Self-correction is the path where a sandbox failure is reflected on and a new candidate is planned.
This script finds every such run in the harness result files and saves its recorded events from the
memory DB, so the report quotes real traces instead of hand-typed text.

Output: evals/results/self_correction_traces.json
Usage:  PYTHONPATH=app .venv/bin/python scripts/export_recoveries.py
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from querypilot.memory import store  # noqa: E402

RES = ROOT / "evals" / "results"


def main() -> None:
    runs, total = [], 0
    for f in sorted((RES / "harness").glob("*.json")):
        rep = json.loads(f.read_text())
        for r in rep["repeats"]:
            for row in r["rows"]:
                total += 1
                if (row.get("attempts") or 0) > 1:
                    events = store.events_since(row["run_id"])
                    runs.append({
                        "file": str(f.relative_to(ROOT)), "label": rep["label"], "repeat": r["repeat"],
                        "task": row["task"], "phase": row["phase"], "run_id": row["run_id"],
                        "attempts": row["attempts"], "success": row["success"], "failed_checks": row["failed_checks"],
                        "speedup": row["speedup"],
                        "events": [{"seq": e["seq"], "node": e["node"], "kind": e["kind"], "title": e["title"],
                                    "detail": e["detail"]} for e in events],
                    })
    out = {"date": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
           "harness_runs_scanned": total, "runs_with_more_than_one_attempt": len(runs), "runs": runs}
    (RES / "self_correction_traces.json").write_text(json.dumps(out, indent=1, default=str))
    print(f"scanned {total} harness runs; {len(runs)} needed more than one attempt")


if __name__ == "__main__":
    main()
