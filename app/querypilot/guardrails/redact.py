"""Guardrail: data minimization before anything is sent to the cloud LLM.

pg_stats holds real data values (most_common_vals, histogram_bounds). The LLM only needs the
shape of the data to reason about selectivity, so we send aggregate statistics and drop values,
except values the user already wrote as literals in their own query (e.g. status = 'completed').
Long free text (table/column comments, values) is truncated.
"""
from __future__ import annotations

from pglast import ast

from .validator import parse_one, walk

MAX_TEXT = 200


def query_literals(sql: str) -> set[str]:
    try:
        stmt = parse_one(sql)
    except ValueError:
        return set()
    out = set()
    for n in walk(stmt):
        if isinstance(n, ast.A_Const) and n.val is not None:
            v = getattr(n.val, "sval", None) or getattr(n.val, "ival", None) or getattr(n.val, "fval", None)
            if v is not None:
                out.add(str(v))
    return out


def clip(text: str | None, limit: int = MAX_TEXT) -> str | None:
    if text is None:
        return None
    text = str(text)
    return text if len(text) <= limit else text[:limit] + f"… [{len(text) - limit} chars truncated]"


def redact_stats(row: dict, literals: set[str]) -> dict:
    """row: one pg_stats row (dict). Returns the LLM-safe summary."""
    mcv = row.get("most_common_vals") or []
    freqs = row.get("most_common_freqs") or []
    kept = {}
    for v, f in zip(mcv, freqs):
        if str(v) in literals:
            kept[clip(str(v), 64)] = round(float(f), 4)
    return {
        "table": row["tablename"],
        "column": row["attname"],
        "null_frac": round(float(row["null_frac"] or 0), 4),
        "n_distinct": float(row["n_distinct"] or 0),
        "correlation": None if row.get("correlation") is None else round(float(row["correlation"]), 3),
        "avg_width": row.get("avg_width"),
        "mcv_count": len(mcv),
        "top_mcv_freq": round(max(freqs), 4) if freqs else None,
        "mcv_for_query_literals": kept,
        "histogram": "present (values withheld)" if row.get("histogram_bounds") else "none",
    }
