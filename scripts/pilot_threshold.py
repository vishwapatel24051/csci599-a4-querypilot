"""Choose and freeze the speedup threshold on PILOT queries (never used in the evaluation set).

Method:
1. Noise floor: measure each pilot query's baseline 3 times (3 fresh clones). The ratio between two
   baselines of the SAME query is pure noise; record the worst ratio.
2. For each pilot query, test one index that should help and one that should not.
3. Threshold = the smallest value that (a) is >= 1.5x, (b) is > 2x the worst noise ratio, and
   (c) rejects every "should not help" index; it must still accept every "should help" index.
Writes app/config/threshold.json (frozen; commit it before running the evaluation).

Usage:  PYTHONPATH=app .venv/bin/python scripts/pilot_threshold.py
"""
from __future__ import annotations

import datetime as dt
import json
import math
import sys

from querypilot.config import THRESHOLD_FILE
from querypilot.db import connect
from querypilot.tools.inspector import load_catalog
from querypilot.tools.sandbox import Baseline, run_trial

PILOTS = [
    {"name": "P1 orders of one customer by status",
     "sql": "SELECT id, total FROM orders WHERE customer_id = 150 AND status = 'shipped' ORDER BY id",
     "good": "CREATE INDEX qp_pilot_cust ON orders (customer_id)",
     "bad": "CREATE INDEX qp_pilot_region ON orders (ship_region)"},
    {"name": "P2 line count for one product",
     "sql": "SELECT count(*) FROM order_items WHERE product_id = 77",
     "good": "CREATE INDEX qp_pilot_prod ON order_items (product_id)",
     "bad": "CREATE INDEX qp_pilot_qty ON order_items (quantity)"},
    {"name": "P3 orders using one coupon",
     "sql": "SELECT id, created_at FROM orders WHERE coupon_code = 'C42' ORDER BY id",
     "good": "CREATE INDEX qp_pilot_coupon ON orders (coupon_code)",
     "bad": "CREATE INDEX qp_pilot_status ON orders (status)"},
    {"name": "P4 refunded orders per customer (low selectivity, marginal)",
     "sql": "SELECT customer_id, count(*) FROM orders WHERE status = 'refunded' "
            "GROUP BY customer_id ORDER BY customer_id",
     "good": "CREATE INDEX qp_pilot_status2 ON orders (status)",
     "bad": "CREATE INDEX qp_pilot_total ON orders (total)"},
]


def main() -> int:
    with connect("agent_ro") as conn:
        catalog, _ = load_catalog(conn)
    report = {"date": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "pilots": []}
    noise_ratios, good, bad = [], [], []
    for p in PILOTS:
        print(f"\n== {p['name']}", flush=True)
        medians = []
        for i in range(3):
            b = Baseline(p["sql"], catalog)
            medians.append(b.measure().median_ms)
        ratio = max(medians) / min(medians)
        noise_ratios.append(ratio)
        print(f"   baseline medians {medians} ms, noise ratio {ratio:.3f}")
        base = Baseline(p["sql"], catalog)
        base.measure()
        rg = run_trial(base, [p["good"]], None, catalog, threshold=1.0)
        rb = run_trial(base, [p["bad"]], None, catalog, threshold=1.0)
        print(f"   good index: {rg.speedup}x  results {rg.checks['results_match']['ok']}")
        print(f"   bad  index: {rb.speedup}x  results {rb.checks['results_match']['ok']}")
        good.append(rg.speedup)
        bad.append(rb.speedup)
        report["pilots"].append({**p, "baseline_medians_ms": medians, "noise_ratio": round(ratio, 3),
                                 "good_speedup": rg.speedup, "bad_speedup": rb.speedup,
                                 "good_plan": rg.candidate["plan_lines"][:3], "bad_plan": rb.candidate["plan_lines"][:3]})
    worst_noise = max(noise_ratios)
    floor = max(1.5, 2 * worst_noise, max(bad) * 1.1)
    threshold = math.ceil(floor * 2) / 2            # round up to the next 0.5x
    ok = all(g >= threshold for g in good)
    report.update({"worst_noise_ratio": round(worst_noise, 3), "max_bad_speedup": max(bad),
                   "min_good_speedup": min(good), "speedup_threshold": threshold,
                   "separates_good_from_bad": ok,
                   "rule": "max(1.5, 2*worst_noise, 1.1*max_bad) rounded up to 0.5x; frozen before evaluation"})
    print(f"\nworst noise {worst_noise:.3f}, max bad {max(bad)}x, min good {min(good)}x -> threshold {threshold}x "
          f"({'separates' if ok else 'DOES NOT separate'} good from bad)")
    if "--write" in sys.argv:
        THRESHOLD_FILE.parent.mkdir(parents=True, exist_ok=True)
        THRESHOLD_FILE.write_text(json.dumps(report, indent=2, default=str) + "\n")
        print(f"wrote {THRESHOLD_FILE}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
