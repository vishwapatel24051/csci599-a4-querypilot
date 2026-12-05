"""Session test matrix, 2026-12-05 (user asked: more cases, locally and on cloud, after saving queries, different cases).
Runs strictly one thing at a time (the sandbox has a single trial database). Real app, real databases, real models.

Phase 0  export the user's own UI runs, then reset the demo state (removes the user's approved eval-e10 index)
Phase 1  validator through the save-query API: 11 unsafe/unsupported queries must be refused, nothing saved
Phase 2  5 new saved queries through the app API, exactly as the browser does (hybrid on the laptop):
         approve one (then re-run it after the approval), reject others, personal data, "Keep on this machine",
         an already-fast query
Phase 3  reset (removes the index approved in phase 2), then the harness on E01, E09, E13 in local, hybrid and
         cloud routing (1 repeat each; harness protocol: 3 attempts, no skip, approvals rejected)
Phase 4  remove the test-* saved queries, reset, write results.json + summary.md
"""
import glob
import json
import os
import subprocess
import time
import urllib.error
import urllib.request

B = "http://127.0.0.1:8000"
REPO = "/Users/vishwa/Desktop/csci599-a4"
OUT = f"{REPO}/evals/results/session_tests_20261205"
os.makedirs(OUT, exist_ok=True)
LOG = open(f"{OUT}/progress.log", "a")
R = {"started": time.strftime("%Y-%m-%d %H:%M:%S %Z"), "commit": subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True).stdout.strip(), "validator": [], "app_runs": [], "harness": [], "notes": []}


def log(*a):
    line = time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a)
    print(line, flush=True)
    LOG.write(line + "\n")
    LOG.flush()


def save():
    json.dump(R, open(f"{OUT}/results.json", "w"), indent=1, default=str)


def call(method, path, body=None, timeout=1200):
    req = urllib.request.Request(B + path, method=method, headers={"content-type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:                                    # noqa: BLE001
            return e.code, {}


def reset(why):
    log("reset_demo:", why)
    p = subprocess.run([f"{REPO}/scripts/reset_demo.sh", "--yes"], cwd=REPO, capture_output=True, text=True)
    log("  ", (p.stdout + p.stderr).strip()[-200:])


# ------------------------------------------------------------------ phase 0
def phase0():
    os.makedirs(f"{REPO}/evals/results/real_ui_run", exist_ok=True)
    for rid in ("QP-1205-211526-c721", "QP-1205-213205-37cd", "QP-1205-215610-45ca"):
        s, d = call("GET", f"/api/runs/{rid}")
        if s != 200:
            log("export skip", rid, s)
            continue
        aid = (d.get("state") or {}).get("approval_id")
        ap = call("GET", f"/api/approvals/{aid}?issue=false")[1] if aid else None
        if ap:
            ap.pop("token", None)
        json.dump({"note": "User's own run through the web UI on 2026-12-05 (exported before the session tests reset "
                           "the demo state).", "run": d, "approval": ap},
                  open(f"{REPO}/evals/results/real_ui_run/user_{rid}.json", "w"), indent=1, default=str)
        log("exported", rid, d["run"]["status"])
    reset("clean start (removes the user's approved eval-e10 index)")


# ------------------------------------------------------------------ phase 1
INVALID = [
    ("delete", "DELETE FROM orders WHERE id = 1"),
    ("update-in-cte", "WITH x AS (UPDATE orders SET total = 0 WHERE id = 1 RETURNING id) SELECT id FROM x"),
    ("two-statements", "SELECT id FROM orders WHERE id = 1; SELECT id FROM customers WHERE id = 1"),
    ("select-into", "SELECT id INTO tmp_copy FROM orders WHERE id = 1"),
    ("for-update", "SELECT id FROM orders WHERE id = 1 FOR UPDATE"),
    ("now", "SELECT id FROM orders WHERE created_at > now() ORDER BY id"),
    ("pg-sleep", "SELECT pg_sleep(5)"),
    ("system-catalog", "SELECT usename FROM pg_catalog.pg_user"),
    ("qp-schema", "SELECT id, status FROM qp.approvals"),
    ("limit-no-unique-order", "SELECT id FROM orders ORDER BY total LIMIT 5"),
    ("window-function", "SELECT id, row_number() OVER (ORDER BY id) AS rn FROM orders WHERE id < 10 ORDER BY id"),
]


def phase1():
    for name, sql in INVALID:
        s, d = call("POST", "/api/queries", {"query_key": f"test-bad-{name}", "title": name, "sql": sql,
                                             "author": "session test"})
        R["validator"].append({"case": name, "sql": sql, "http": s, "refused": s == 400,
                               "reason": (d.get("detail") if isinstance(d, dict) else str(d))})
        log("validator", name, s, str(d.get("detail", ""))[:110])
        time.sleep(0.4)
    keys = {q["query_key"] for q in call("GET", "/api/queries")[1]}
    R["notes"].append(f"invalid queries saved anyway: {sorted(k for k in keys if k.startswith('test-bad-'))}")
    save()


# ------------------------------------------------------------------ phase 2
QUERIES = [
    ("test-product-by-sku", "Product by SKU (unique index exists)",
     "SELECT id, name, price FROM products WHERE sku = 'SKU-000001' ORDER BY id"),
    ("test-orders-by-customer", "Orders of one customer",
     "SELECT id, status, total FROM orders WHERE customer_id = 12345 ORDER BY id"),
    ("test-weekly-status-totals", "Order count and revenue per status for one week",
     "SELECT status, count(*) AS n, sum(total) AS revenue FROM orders WHERE created_at >= DATE '2026-02-01' "
     "AND created_at < DATE '2026-02-08' GROUP BY status ORDER BY status"),
    ("test-customers-by-name", "Customers with one name (personal data: local only)",
     "SELECT id, region FROM customers WHERE name = 'Customer 4242' ORDER BY id"),
    ("test-orders-by-coupon", "Orders that used one coupon",
     "SELECT id, total FROM orders WHERE coupon_code = 'C925' ORDER BY id"),
]


def wait_run(rid, limit_s=1500):
    t0 = time.time()
    while time.time() - t0 < limit_s:
        s, d = call("GET", f"/api/runs/{rid}")
        st = d.get("state") or {}
        if d.get("run", {}).get("status") not in ("running", None) or st.get("waiting_for_approval"):
            return d
        time.sleep(3)
    return call("GET", f"/api/runs/{rid}")[1]


def summarize_run(d):
    st, u, run = d.get("state") or {}, d.get("usage") or {}, d.get("run") or {}
    best = st.get("best") or {}
    return {"run_id": run.get("run_id"), "status": run.get("status"),
            "target_ms_before": ((st.get("inspection") or {}).get("target_timing") or {}).get("median_ms"),
            "attempts": [{"speedup": a.get("speedup"), "failed_checks": a.get("failed_checks"),
                          "indexes": (a.get("candidate") or {}).get("indexes"),
                          "rewrite": ((a.get("candidate") or {}).get("rewrite") or {}).get("kind")}
                         for a in st.get("attempts") or []],
            "best_speedup": best.get("speedup"), "sandbox_ms": [best.get("baseline_ms"), best.get("candidate_ms")],
            "target_after": st.get("target_after"), "decision": (st.get("decision") or {}).get("status"),
            "memory_hits": len(st.get("memory_hits") or []),
            "llm_calls": u.get("calls"), "cloud_calls": u.get("cloud_calls"), "local_calls": u.get("local_calls"),
            "failed_calls": u.get("failed_calls"), "cloud_tokens": u.get("cloud_tokens"),
            "local_tokens": u.get("local_tokens"), "error": st.get("error")}


def run_app(key, local_only=False, decision=None, label=None):
    version = max(q["version"] for q in call("GET", "/api/queries")[1] if q["query_key"] == key)
    for _ in range(40):
        s, d = call("POST", "/api/runs", {"query_key": key, "version": version, "local_only": local_only})
        if s < 300 and isinstance(d, dict) and d.get("run_id"):
            break
        log("  start refused", s, d, "- retrying in 15 s")
        time.sleep(15)
    rid, t0 = d["run_id"], time.time()
    log("app run", label or key, rid, "local_only" if local_only else "")
    d = wait_run(rid)
    t_test = round(time.time() - t0, 1)
    dec = None
    st = d.get("state") or {}
    if st.get("waiting_for_approval") and decision:
        aid = st["approval_id"]
        tok = call("GET", f"/api/approvals/{aid}")[1].get("token")
        t1 = time.time()
        s, dec = call("POST", f"/api/approvals/{aid}/decision",
                      {"action": decision, "token": tok, "reviewer": "session test"})
        log("  decision", decision, s, (dec or {}).get("status"), str((dec or {}).get("reason", ""))[:80])
        d = wait_run(rid, 600)
        for _ in range(40):                                  # until the resumed run has finished
            if d.get("run", {}).get("status") not in ("running", "awaiting_approval"):
                break
            time.sleep(3)
            d = call("GET", f"/api/runs/{rid}")[1]
        t_dec = round(time.time() - t1, 1)
    else:
        t_dec = None
    row = {"case": label or key, "query_key": key, "local_only_requested": local_only, "decision_requested": decision,
           "wall_s_to_result": t_test, "wall_s_decision": t_dec, **summarize_run(d)}
    R["app_runs"].append(row)
    save()
    log("  ->", row["status"], "best", row["best_speedup"], "target", row["target_ms_before"], "ms; after",
        row["target_after"], "; calls cloud/local", row["cloud_calls"], "/", row["local_calls"], "; wall", t_test, "s")
    json.dump(d, open(f"{OUT}/app_{row['run_id']}.json", "w"), indent=1, default=str)
    return row


def phase2():
    for key, title, sql in QUERIES:
        s, d = call("POST", "/api/queries", {"query_key": key, "title": title, "sql": sql, "author": "session test"})
        log("saved", key, s, d.get("version") if isinstance(d, dict) else d)
        time.sleep(0.4)
    run_app("test-product-by-sku", label="already fast (unique index on sku)")
    run_app("test-orders-by-customer", decision="approve", label="new query, approved")
    run_app("test-orders-by-customer", label="same query again after the approval")
    run_app("test-weekly-status-totals", decision="reject", label="aggregate over one week, rejected")
    run_app("test-customers-by-name", decision="reject", label="personal data (name): automatic local only")
    run_app("test-orders-by-coupon", local_only=True, decision="reject", label="'Keep on this machine' ticked")


# ------------------------------------------------------------------ phase 3
def phase3():
    reset("before the harness: removes the index approved in phase 2")
    for mode in ("local", "hybrid", "cloud"):
        label = f"session-{mode}"
        logf = f"{OUT}/harness_{mode}.log"
        log("harness", mode, "E01,E09,E13 x1")
        t0 = time.time()
        with open(logf, "w") as f:
            p = subprocess.run([f"{REPO}/.venv/bin/python", "-u", "evals/harness.py", "--label", label, "--outdir",
                                "session_tests_20261205/harness", "--tasks", "E01,E09,E13", "--repeats", "1",
                                "--routing", mode], cwd=REPO, env={**os.environ, "PYTHONPATH": "app"},
                               stdout=f, stderr=subprocess.STDOUT)
        files = sorted(glob.glob(f"{OUT}/harness/{label}_*.json"))
        rows = []
        if files:
            rep = json.load(open(files[-1]))
            for r in rep["repeats"]:
                for x in r["rows"]:
                    rows.append({k: x.get(k) for k in ("task", "status", "success", "attempts", "first_pass_attempt",
                                                       "speedup", "baseline_ms", "candidate_ms", "local_only",
                                                       "cloud_calls", "local_calls", "failed_calls", "cloud_tokens",
                                                       "local_tokens", "wall_s", "error")})
        R["harness"].append({"mode": mode, "exit": p.returncode, "minutes": round((time.time() - t0) / 60, 1),
                             "rows": rows})
        save()
        for x in rows:
            log("  ", mode, x["task"], x["status"], "speedup", x["speedup"], "attempts", x["attempts"],
                "cloud/local", x["cloud_calls"], "/", x["local_calls"], "wall", x["wall_s"])


# ------------------------------------------------------------------ phase 4
def phase4():
    reset("final")
    sql = "DELETE FROM qp.saved_queries WHERE query_key LIKE 'test-%' AND source = 'user';"
    p = subprocess.run(["docker", "compose", "exec", "-T", "target", "psql", "-U", "qp_admin", "-d", "orders_demo",
                        "-c", sql], cwd=REPO, capture_output=True, text=True)
    log("removed test saved queries:", (p.stdout + p.stderr).strip())
    R["finished"] = time.strftime("%Y-%m-%d %H:%M:%S %Z")
    save()


if __name__ == "__main__":
    for ph in (phase0, phase1, phase2, phase3, phase4):
        try:
            ph()
        except Exception as e:                               # noqa: BLE001  (keep going: report what happened)
            log("PHASE FAILED", ph.__name__, type(e).__name__, e)
            R["notes"].append(f"{ph.__name__} failed: {type(e).__name__}: {e}")
            save()
    log("ALL DONE")
