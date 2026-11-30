"""Inspector tools: read-only facts about the target, always as agent_ro.

Every SQL string is re-validated here before it runs, even though the graph validated it already
(the inspector must not depend on its caller being correct).
"""
from __future__ import annotations

import json
import statistics
import time

from psycopg.rows import dict_row

from ..catalog import Catalog, Column, Table
from ..db import connect
from ..guardrails.redact import clip, query_literals, redact_stats
from ..guardrails.validator import parse_one, validate_query, walk, _col  # noqa: PLC2701
from pglast import ast

_CATALOG_SQL = """
SELECT c.relname AS table, c.reltuples::bigint AS rows, obj_description(c.oid, 'pg_class') AS comment,
       a.attname AS column, format_type(a.atttypid, a.atttypmod) AS type, a.attnotnull AS not_null,
       col_description(c.oid, a.attnum) AS column_comment, s.n_distinct
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
LEFT JOIN pg_stats s ON s.schemaname = 'public' AND s.tablename = c.relname AND s.attname = a.attname
WHERE c.relkind = 'r'
ORDER BY c.relname, a.attnum
"""

_INDEX_SQL = """
SELECT t.relname AS table, i.relname AS index, pg_get_indexdef(x.indexrelid) AS indexdef,
       x.indisunique AS is_unique, x.indpred IS NULL AS full_index, x.indexprs IS NULL AS plain_columns,
       ARRAY(SELECT a.attname FROM unnest(x.indkey[0:x.indnkeyatts - 1]) WITH ORDINALITY k(attnum, ord)
             JOIN pg_attribute a ON a.attrelid = x.indrelid AND a.attnum = k.attnum ORDER BY k.ord) AS key_columns
FROM pg_index x
JOIN pg_class t ON t.oid = x.indrelid
JOIN pg_class i ON i.oid = x.indexrelid
JOIN pg_namespace n ON n.oid = t.relnamespace AND n.nspname = 'public'
ORDER BY t.relname, i.relname
"""


def load_catalog(conn) -> tuple[Catalog, dict]:
    """Returns (catalog, comments). Comments are untrusted free text kept separate from the catalog."""
    comments: dict[str, dict] = {}
    tables: dict[str, Table] = {}
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(_CATALOG_SQL)
        for r in cur.fetchall():
            t = tables.setdefault(r["table"], Table(r["table"], {}, [], {}, max(int(r["rows"]), 0)))
            t.columns[r["column"]] = Column(r["column"], r["type"], bool(r["not_null"]),
                                            float(r["n_distinct"]) if r["n_distinct"] is not None else None)
            c = comments.setdefault(r["table"], {"table": r["comment"], "columns": {}})
            if r["column_comment"]:
                c["columns"][r["column"]] = r["column_comment"]
        cur.execute(_INDEX_SQL)
        for r in cur.fetchall():
            t = tables.get(r["table"])
            if not t:
                continue
            t.indexes[r["index"]] = r["indexdef"]
            if r["is_unique"] and r["full_index"] and r["plain_columns"]:
                key = tuple(r["key_columns"])
                if key not in t.unique_keys:
                    t.unique_keys.append(key)
        cur.execute("SELECT current_setting('server_version_num')::int AS v, current_setting('TimeZone') AS tz, "
                    "current_database() AS db, "
                    "(SELECT datcollate FROM pg_database WHERE datname = current_database()) AS coll")
        meta = cur.fetchone()
    cat = Catalog(tables=tables, server_version_num=meta["v"], db_timezone=meta["tz"], database=meta["db"],
                  collation=meta["coll"])
    return cat, comments


def referenced_columns(sql: str, catalog: Catalog) -> dict[str, set[str]]:
    stmt = parse_one(sql)
    aliases: dict[str, str] = {}
    for n in walk(stmt):
        if isinstance(n, ast.RangeVar) and n.relname.lower() in catalog.tables:
            aliases[(n.alias.aliasname if n.alias else n.relname).lower()] = n.relname.lower()
            aliases[n.relname.lower()] = n.relname.lower()
    out: dict[str, set[str]] = {t: set() for t in set(aliases.values())}
    for n in walk(stmt):
        c = _col(n)
        if not c:
            continue
        q, name = c
        if q and q in aliases:
            out[aliases[q]].add(name)
        else:
            for t in out:
                if name in catalog.tables[t].columns:
                    out[t].add(name)
    return out


def column_stats(conn, sql: str, catalog: Catalog) -> list[dict]:
    refs = referenced_columns(sql, catalog)
    literals = query_literals(sql)
    rows = []
    with conn.cursor(row_factory=dict_row) as cur:
        for table, cols in sorted(refs.items()):
            if not cols:
                continue
            cur.execute(
                "SELECT tablename, attname, null_frac, n_distinct, correlation, avg_width, "
                "most_common_vals::text::text[] AS most_common_vals, most_common_freqs, "
                "histogram_bounds IS NOT NULL AS histogram_bounds "
                "FROM pg_stats WHERE schemaname = 'public' AND tablename = %s AND attname = ANY(%s) ORDER BY attname",
                (table, sorted(cols)))
            rows += [redact_stats(r, literals) for r in cur.fetchall()]
    return rows


def explain(conn, sql: str, catalog: Catalog, analyze: bool = True) -> dict:
    v = validate_query(sql, catalog)
    if not v:
        raise PermissionError(f"inspector refused unvalidated SQL: {v.errors}")
    opts = "ANALYZE, BUFFERS, FORMAT JSON" if analyze else "FORMAT JSON"
    with conn.cursor() as cur:
        cur.execute(f"EXPLAIN ({opts}) {sql}")
        doc = cur.fetchone()[0]
    return doc[0] if isinstance(doc, list) else json.loads(doc)[0]


def plan_lines(plan: dict, limit: int = 40) -> list[str]:
    """Compact, LLM- and UI-friendly rendering of an EXPLAIN JSON plan."""
    out: list[str] = []

    def rec(node, depth):
        if len(out) >= limit:
            return
        parts = [node.get("Node Type", "?")]
        if node.get("Index Name"):
            parts.append(f"using {node['Index Name']}")
        if node.get("Relation Name"):
            parts.append(f"on {node['Relation Name']}")
        est = node.get("Plan Rows")
        act = node.get("Actual Rows")
        parts.append(f"(est rows={est}" + (f", actual rows={act}" if act is not None else "") +
                     (f", time={node['Actual Total Time']:.1f} ms" if node.get("Actual Total Time") is not None else "") + ")")
        for key in ("Index Cond", "Filter", "Sort Key", "Recheck Cond"):
            if node.get(key):
                val = node[key] if isinstance(node[key], str) else ", ".join(node[key])
                parts.append(f"{key}: {clip(val, 160)}")
        if node.get("Rows Removed by Filter"):
            parts.append(f"rows removed by filter={node['Rows Removed by Filter']}")
        out.append("  " * depth + " ".join(parts))
        for child in node.get("Plans", []) or []:
            rec(child, depth + 1)

    rec(plan["Plan"], 0)
    if plan.get("Execution Time") is not None:
        out.append(f"Planning {plan.get('Planning Time', 0):.2f} ms, execution {plan['Execution Time']:.2f} ms")
    return out


def plan_node_types(plan: dict) -> list[dict]:
    found = []

    def rec(n):
        found.append({"type": n.get("Node Type"), "index": n.get("Index Name"), "relation": n.get("Relation Name")})
        for c in n.get("Plans", []) or []:
            rec(c)
    rec(plan["Plan"])
    return found


def time_on_target(conn, sql: str, catalog: Catalog, runs: int = 3) -> dict:
    """Display-only latency on the target (the speedup check is measured sandbox-vs-sandbox)."""
    samples = []
    for _ in range(runs + 1):
        plan = explain(conn, sql, catalog, analyze=True)
        samples.append(plan["Planning Time"] + plan["Execution Time"])
    return {"median_ms": round(statistics.median(samples[1:]), 2), "samples_ms": [round(s, 2) for s in samples[1:]]}


def inspect(sql: str) -> dict:
    """Everything the planner node needs, gathered as agent_ro."""
    t0 = time.perf_counter()
    with connect("agent_ro") as conn:
        catalog, comments = load_catalog(conn)
        v = validate_query(sql, catalog)
        if not v:
            raise PermissionError(f"query rejected: {v.errors}")
        plan = explain(conn, sql, catalog, analyze=True)
        stats = column_stats(conn, sql, catalog)
        timing = time_on_target(conn, sql, catalog, runs=3)
    tables = v.info["tables"]
    return {
        "catalog": catalog,
        "tables": tables,
        "server_version_num": catalog.server_version_num,
        "timezone": catalog.db_timezone,
        "collation": catalog.collation,
        "schema": {t: {"rows": catalog.tables[t].row_estimate,
                       "columns": {c.name: f"{c.type}{' NOT NULL' if c.not_null else ''}"
                                   for c in catalog.tables[t].columns.values()},
                       "indexes": catalog.tables[t].indexes,
                       "unique_keys": [list(k) for k in catalog.tables[t].unique_keys],
                       "fingerprint": catalog.tables[t].fingerprint()} for t in tables},
        # Free-text metadata is untrusted: delivered separately and clipped (it can carry injected text).
        "untrusted_comments": {t: {"table": clip(comments.get(t, {}).get("table")),
                                   "columns": {k: clip(x) for k, x in comments.get(t, {}).get("columns", {}).items()}}
                               for t in tables},
        "plan": plan,
        "plan_lines": plan_lines(plan),
        "stats": stats,
        "target_timing": timing,
        "schema_hash": catalog.schema_hash(),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
    }
