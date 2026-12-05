"""Evidence for hybrid cloud-local routing, read from the memory DB for every run in evals/results/harness_routing/.

For each result file: how many runs were local-only and how many cloud requests those runs made (every attempt counts,
including failed ones, since a failed request has still sent the prompt); cloud and local tokens split into prompt and
completion (for the cost estimate); route rules used; fallbacks by direction; failed calls by provider.
Writes evals/results/routing_check.json. Needs the local Docker stack (queries through `docker compose exec`).
Usage: python3 scripts/check_routing.py
"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "evals" / "results"


def query(sql: str) -> list[list[str]]:
    out = subprocess.run(["docker", "compose", "exec", "-T", "memory", "psql", "-U", "mem_admin", "-d", "qp_memory",
                          "-AtF", "\t", "-c", sql], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [line.split("\t") for line in out.splitlines() if line]


def ids_sql(ids: list[str]) -> str:
    return ",".join("'" + i.replace("'", "") + "'" for i in ids)


def main() -> None:
    report = {"date": dt.date.today().isoformat(), "files": []}
    for f in sorted((RES / "harness_routing").glob("*.json")):
        rep = json.loads(f.read_text())
        rows = [x for r in rep["repeats"] for x in r["rows"] if x.get("run_id")]
        if not rows:
            continue
        ids = [x["run_id"] for x in rows]
        local_only = {x["run_id"] for x in rows if x.get("local_only")}
        usage = query("SELECT run_id, provider, ok, count(*), coalesce(sum(prompt_tokens),0), "
                      "coalesce(sum(completion_tokens),0) FROM llm_usage WHERE run_id IN (" + ids_sql(ids) + ") "
                      "GROUP BY 1, 2, 3")
        tok = Counter()
        cloud_attempts_local_only = 0
        failed = Counter()
        for run_id, provider, ok, n, pt, ct in usage:
            if provider == "cloud" and run_id in local_only:
                cloud_attempts_local_only += int(n)
            if ok == "f":
                failed[provider] += int(n)
            else:
                tok[f"{provider}_calls"] += int(n)
                tok[f"{provider}_prompt"] += int(pt)
                tok[f"{provider}_completion"] += int(ct)
        events = query("SELECT detail->>'rule', detail->>'provider', coalesce(detail->'fallback_from'->>'provider','') "
                       "FROM run_events WHERE kind = 'route' AND detail ? 'provider' AND run_id IN (" + ids_sql(ids) + ")")
        rules = Counter(r for r, _, _ in events)
        fallbacks = Counter(f"{src}->{dst}" for _, dst, src in events if src)
        report["files"].append({
            "file": str(f.relative_to(ROOT)), "label": rep["label"], "routing": rep.get("routing"),
            "cloud_down_drill": rep.get("cloud_down_drill", False), "runs": len(rows),
            "local_only_runs": len(local_only), "cloud_requests_in_local_only_runs": cloud_attempts_local_only,
            "tokens": dict(tok), "failed_calls": dict(failed), "route_rules": dict(rules),
            "fallbacks": dict(fallbacks)})
        print(f"{f.name}: {len(rows)} runs, {len(local_only)} local-only, cloud requests in them: "
              f"{cloud_attempts_local_only}; rules {dict(rules)}; fallbacks {dict(fallbacks)}; failed {dict(failed)}")
    (RES / "routing_check.json").write_text(json.dumps(report, indent=1) + "\n")
    print("wrote evals/results/routing_check.json")


if __name__ == "__main__":
    main()
