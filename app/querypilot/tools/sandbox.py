"""Sandbox tester: proves a candidate on a throwaway clone of the template database.

Protocol (from the proposal):
* reset from the template before every trial (CREATE DATABASE ... TEMPLATE, FILE_COPY);
* ANALYZE after index changes;
* discard 1 warm-up run (it is also the run whose rows are compared), then median of 5 timed runs;
* pass = results match as a multiset (and in order when the query has ORDER BY)
         AND median speedup >= frozen threshold AND no guardrail violated.
Baseline and candidate are both measured here, sandbox vs sandbox, with the same protocol.
"""
from __future__ import annotations

import statistics
import threading
import time
from collections import Counter
from dataclasses import asdict, dataclass, field

import psycopg

from ..catalog import Catalog
from ..config import get_settings, speedup_threshold
from ..db import connect
from ..guardrails.validator import parse_one, validate_index, validate_query
from .inspector import plan_lines, plan_node_types

TEMPLATE_DB = "orders_template"
TRIAL_DB = "qp_trial"
MAX_RESULT_ROWS = 250_000
_LOCK = threading.Lock()          # one sandbox trial at a time (single trial database)


@dataclass
class Timing:
    median_ms: float
    samples_ms: list[float]
    plan_lines: list[str]
    plan_nodes: list[dict]


@dataclass
class TrialResult:
    passed: bool
    checks: dict = field(default_factory=dict)            # name -> {"ok": bool, "detail": str}
    baseline: dict | None = None
    candidate: dict | None = None
    speedup: float | None = None
    threshold: float | None = None
    rows_baseline: int | None = None
    rows_candidate: int | None = None
    error: str | None = None
    elapsed_s: float = 0.0

    def failed_checks(self) -> list[str]:
        return [k for k, v in self.checks.items() if not v["ok"]]

    def to_dict(self) -> dict:
        return asdict(self)


def reset_trial_db() -> float:
    t0 = time.perf_counter()
    with connect("sandbox") as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {TRIAL_DB} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {TRIAL_DB} TEMPLATE {TEMPLATE_DB} STRATEGY FILE_COPY")
    return time.perf_counter() - t0


def sync_template(target_catalog: Catalog) -> list[str]:
    """Replay indexes that exist on the target but not in the template (e.g. after an approval),
    so sandbox trials always run against the target's current schema."""
    created = []
    with connect("sandbox", TEMPLATE_DB) as conn:
        existing = {r[0] for r in conn.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'").fetchall()}
        for tname, table in target_catalog.tables.items():
            for iname, idef in table.indexes.items():
                if iname in existing:
                    continue
                if not validate_index(idef.replace(" ON public.", " ON "), target_catalog):
                    continue       # only QueryPilot-style btree indexes are replayed
                conn.execute(idef)
                conn.execute(f"ANALYZE {tname}")
                created.append(iname)
    return created


def template_matches(target_catalog: Catalog) -> bool:
    with connect("sandbox", TEMPLATE_DB) as conn:
        names = {r[0] for r in conn.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'").fetchall()}
    return all(i in names for t in target_catalog.tables.values() for i in t.indexes)


def _rows(conn, sql: str) -> list[tuple]:
    with conn.cursor() as cur:
        cur.execute(sql)
        rows = cur.fetchmany(MAX_RESULT_ROWS + 1)
    if len(rows) > MAX_RESULT_ROWS:
        raise RuntimeError(f"result larger than {MAX_RESULT_ROWS} rows: too large to verify")
    return rows


def _tell(progress, event: dict) -> None:
    """Live progress for the UI. Called between timed runs (never inside one); a failure here never affects a trial."""
    if progress:
        try:
            progress(event)
        except Exception:                        # noqa: BLE001
            pass


def _measure(conn, sql: str, runs: int, warmup: int, progress=None) -> tuple[Timing, list[tuple]]:
    _tell(progress, {"stage": "warmup", "n": runs})
    rows = _rows(conn, sql)                      # warm-up run #1: fetch rows for the result check, timing discarded
    for _ in range(max(warmup - 1, 0)):
        _rows(conn, sql)
    samples, plan = [], None
    for i in range(runs):
        with conn.cursor() as cur:
            cur.execute(f"EXPLAIN (ANALYZE, TIMING OFF, SUMMARY ON, FORMAT JSON) {sql}")
            doc = cur.fetchone()[0][0]
        samples.append(doc["Planning Time"] + doc["Execution Time"])
        plan = plan or doc
        _tell(progress, {"stage": "sample", "i": i + 1, "n": runs, "ms": round(samples[-1], 3),
                         "median_ms": round(statistics.median(samples), 3)})
    return Timing(round(statistics.median(samples), 3), [round(s, 3) for s in samples],
                  plan_lines(plan), plan_node_types(plan)), rows


def results_match(a: list[tuple], b: list[tuple], ordered: bool) -> tuple[bool, str]:
    if len(a) != len(b):
        return False, f"row count differs: baseline {len(a)} vs candidate {len(b)}"
    ca, cb = Counter(a), Counter(b)
    if ca != cb:
        missing = sum((ca - cb).values())
        extra = sum((cb - ca).values())
        return False, f"rows differ as a multiset: {missing} baseline rows missing, {extra} unexpected rows"
    if ordered and a != b:
        first = next(i for i, (x, y) in enumerate(zip(a, b)) if x != y)
        return False, f"same rows but different order (first difference at row {first + 1})"
    return True, f"{len(a)} rows identical" + (" in the same order" if ordered else " as a multiset")


class Baseline:
    """Baseline measured once per run on a fresh clone (sandbox), reused for each candidate."""

    def __init__(self, sql: str, catalog: Catalog):
        self.sql = sql
        self.catalog = catalog
        self.timing: Timing | None = None
        self.rows: list[tuple] | None = None

    def measure(self, progress=None) -> Timing:
        s = get_settings()
        with _LOCK:
            reset_trial_db()
            with connect("sandbox", TRIAL_DB) as conn:
                self.timing, self.rows = _measure(conn, self.sql, s.timing_runs, s.warmup_runs, progress)
        return self.timing


def plan_uses_change(index_names: list[str], plan_nodes: list[dict], has_rewrite: bool) -> tuple[bool, str]:
    """A speedup only counts if the candidate changed the plan. An index-only candidate whose indexes appear
    nowhere in the measured plan runs the baseline plan, so any timing difference is cache warmth or noise
    (seen on a VM with slower disks: same Seq Scan, 2.95x faster only because CREATE INDEX had read the table)."""
    if has_rewrite:
        return True, "query rewritten: the plan comes from the new SQL"
    wanted = {n.lower() for n in index_names}
    used = sorted({(n.get("index") or "").lower() for n in plan_nodes} & wanted)
    if used:
        return True, f"plan uses {', '.join(used)}"
    return False, (f"the plan did not use {', '.join(sorted(wanted)) or 'any new index'}: it is the baseline plan, "
                   "so the timing difference is caching/noise, not an effect of the change")


def run_trial(baseline: Baseline, index_ddls: list[str], rewrite_sql: str | None,
              catalog: Catalog, threshold: float | None = None, progress=None) -> TrialResult:
    """Test one candidate (0-2 indexes and/or a rewrite). Caller has validated it; we re-validate."""
    s = get_settings()
    t0 = time.perf_counter()
    threshold = threshold if threshold is not None else speedup_threshold()
    res = TrialResult(passed=False, threshold=threshold)
    query = rewrite_sql or baseline.sql

    # Guardrail re-check (the sandbox never runs SQL that failed validation).
    problems = []
    for ddl in index_ddls:
        v = validate_index(ddl, catalog)
        problems += v.errors
    vq = validate_query(query, catalog)
    problems += vq.errors
    res.checks["guardrails"] = {"ok": not problems, "detail": "; ".join(problems) or "all statements validated"}
    if problems:
        res.elapsed_s = round(time.perf_counter() - t0, 2)
        return res

    if baseline.timing is None:
        baseline.measure()
    ordered = bool(parse_one(baseline.sql).sortClause)
    try:
        with _LOCK:
            reset_trial_db()
            with connect("sandbox", TRIAL_DB) as conn:
                tables = set()
                for ddl in index_ddls:
                    _tell(progress, {"stage": "index", "ddl": ddl})
                    t_idx = time.perf_counter()
                    conn.execute(ddl)
                    _tell(progress, {"stage": "index_built", "ddl": ddl, "ms": round((time.perf_counter() - t_idx) * 1000)})
                    tables.add(validate_index(ddl, catalog).info["table"])
                for t in sorted(tables):
                    conn.execute(f"ANALYZE {t}")
                timing, rows = _measure(conn, query, s.timing_runs, s.warmup_runs, progress)
    except psycopg.Error as e:
        msg = (e.diag.message_primary or str(e)).strip()
        res.error = f"PostgreSQL error: {msg}"
        res.checks["executes"] = {"ok": False, "detail": res.error}
        res.elapsed_s = round(time.perf_counter() - t0, 2)
        return res
    except RuntimeError as e:
        res.error = str(e)
        res.checks["executes"] = {"ok": False, "detail": res.error}
        res.elapsed_s = round(time.perf_counter() - t0, 2)
        return res

    res.checks["executes"] = {"ok": True, "detail": "candidate ran without errors"}
    ok, detail = results_match(baseline.rows, rows, ordered)
    res.checks["results_match"] = {"ok": ok, "detail": detail}
    res.baseline = asdict(baseline.timing)
    res.candidate = asdict(timing)
    res.rows_baseline, res.rows_candidate = len(baseline.rows), len(rows)
    res.speedup = round(baseline.timing.median_ms / max(timing.median_ms, 1e-3), 2)
    res.checks["speedup"] = {
        "ok": res.speedup >= threshold,
        "detail": f"median {baseline.timing.median_ms:.2f} ms -> {timing.median_ms:.2f} ms = {res.speedup}x "
                  f"(threshold {threshold}x)",
    }
    used_ok, used_detail = plan_uses_change([validate_index(d, catalog).info["name"] for d in index_ddls],
                                            timing.plan_nodes, rewrite_sql is not None)
    res.checks["plan_uses_change"] = {"ok": used_ok, "detail": used_detail}
    res.passed = all(c["ok"] for c in res.checks.values())
    res.elapsed_s = round(time.perf_counter() - t0, 2)
    return res
