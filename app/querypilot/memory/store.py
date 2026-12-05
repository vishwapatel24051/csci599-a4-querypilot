"""Long-term memory (memory Postgres, its own named volume) — the system of record for:

* tuning_outcomes: what was tried per table, keyed by per-table schema fingerprints (before/after);
* runs / run_events: every run and every step the Agent activity panel shows (survives restarts);
* llm_usage: tokens and latency per LLM call (cost analysis);
* docs_chunks: the version-matched PostgreSQL docs snapshot with a full-text index.
LangGraph checkpoints live in the same database (PostgresSaver tables), so a pending approval
survives `docker compose down` / `up`. No in-process store is used as the system of record.
"""
from __future__ import annotations

import json
import threading
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ..config import get_settings
from ..db import connect

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id        text PRIMARY KEY,
    query_key     text NOT NULL,
    query_version int  NOT NULL,
    sql_text      text NOT NULL,
    status        text NOT NULL DEFAULT 'running',
    model         text,
    config        jsonb NOT NULL DEFAULT '{}'::jsonb,
    summary       jsonb NOT NULL DEFAULT '{}'::jsonb,
    approval_id   bigint,
    created_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz
);
CREATE TABLE IF NOT EXISTS run_events (
    id      bigserial PRIMARY KEY,
    run_id  text NOT NULL REFERENCES runs(run_id),
    seq     int  NOT NULL,
    ts      timestamptz NOT NULL DEFAULT now(),
    node    text NOT NULL,
    kind    text NOT NULL,
    title   text NOT NULL,
    detail  jsonb NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (run_id, seq)
);
CREATE TABLE IF NOT EXISTS llm_usage (
    id                bigserial PRIMARY KEY,
    run_id            text,
    node              text NOT NULL,
    model             text NOT NULL,
    prompt_tokens     int,
    completion_tokens int,
    latency_ms        int,
    ok                boolean NOT NULL,
    error             text,
    ts                timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS tuning_outcomes (
    id                 bigserial PRIMARY KEY,
    created_at         timestamptz NOT NULL DEFAULT now(),
    run_id             text NOT NULL,
    query_key          text NOT NULL,
    query_version      int  NOT NULL,
    table_name         text NOT NULL,
    fingerprint_before text NOT NULL,
    fingerprint_after  text NOT NULL,
    outcome            text NOT NULL,   -- applied | rejected | failed_checks | refused
    change_kind        text,
    change             jsonb NOT NULL DEFAULT '{}'::jsonb,
    speedup            numeric,
    baseline_ms        numeric,
    candidate_ms       numeric,
    failed_checks      text[] NOT NULL DEFAULT '{}',
    lesson             text NOT NULL
);
ALTER TABLE tuning_outcomes ADD COLUMN IF NOT EXISTS namespace text NOT NULL DEFAULT 'app';
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS provider text NOT NULL DEFAULT 'cloud';
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS route_reason text;
CREATE INDEX IF NOT EXISTS tuning_outcomes_table_idx ON tuning_outcomes (namespace, table_name, created_at DESC);
CREATE TABLE IF NOT EXISTS docs_chunks (
    chunk_id text PRIMARY KEY,
    source   text NOT NULL,
    version  int  NOT NULL,
    page     text NOT NULL,
    url      text NOT NULL,
    section  text NOT NULL,
    title    text NOT NULL,
    body     text NOT NULL,
    sha256   text NOT NULL,
    tsv      tsvector GENERATED ALWAYS AS (to_tsvector('english', title || ' ' || body)) STORED
);
CREATE INDEX IF NOT EXISTS docs_chunks_tsv_idx ON docs_chunks USING gin (tsv);
"""

_seq_lock = threading.Lock()
_listeners: list = []          # in-process callbacks (CLI printing); the UI reads run_events from the DB


def migrate() -> None:
    with connect("memory") as conn:
        conn.execute(SCHEMA)


def add_listener(fn) -> None:
    _listeners.append(fn)


# ------------------------------------------------------------------ runs + events
def create_run(run_id: str, query_key: str, version: int, sql: str, model: str, config: dict) -> None:
    with connect("memory") as conn:
        conn.execute("INSERT INTO runs (run_id, query_key, query_version, sql_text, model, config) "
                     "VALUES (%s, %s, %s, %s, %s, %s)", (run_id, query_key, version, sql, model, Jsonb(config)))


def update_run(run_id: str, **fields) -> None:
    if not fields:
        return
    sets, vals = [], []
    for k, v in fields.items():
        if k not in ("status", "summary", "approval_id", "finished_at"):
            raise ValueError(k)
        if k == "finished_at" and v == "now":
            sets.append("finished_at = now()")
            continue
        sets.append(f"{k} = %s")
        vals.append(Jsonb(v) if isinstance(v, (dict, list)) else v)
    with connect("memory") as conn:
        conn.execute(f"UPDATE runs SET {', '.join(sets)} WHERE run_id = %s", (*vals, run_id))


def emit(run_id: str, node: str, kind: str, title: str, detail: dict | None = None) -> None:
    detail = json.loads(json.dumps(detail or {}, default=str))
    with _seq_lock, connect("memory") as conn:
        conn.execute(
            "INSERT INTO run_events (run_id, seq, node, kind, title, detail) "
            "SELECT %s, coalesce(max(seq), 0) + 1, %s, %s, %s, %s FROM run_events WHERE run_id = %s",
            (run_id, node, kind, title, Jsonb(detail), run_id))
    for fn in _listeners:
        try:
            fn(run_id, node, kind, title, detail)
        except Exception:
            pass


def events_since(run_id: str, after_seq: int = 0) -> list[dict]:
    with connect("memory") as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT seq, ts, node, kind, title, detail FROM run_events WHERE run_id = %s AND seq > %s "
                    "ORDER BY seq", (run_id, after_seq))
        return cur.fetchall()


def get_run(run_id: str) -> dict | None:
    with connect("memory") as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT * FROM runs WHERE run_id = %s", (run_id,))
        return cur.fetchone()


def list_runs(limit: int = 100) -> list[dict]:
    with connect("memory") as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT r.*, (SELECT coalesce(sum(prompt_tokens + completion_tokens), 0) FROM llm_usage u "
                    "WHERE u.run_id = r.run_id) AS tokens FROM runs r "
                    "WHERE coalesce(r.config->>'namespace', 'app') = %s ORDER BY created_at DESC LIMIT %s",
                    (get_settings().memory_namespace, limit))
        return cur.fetchall()


# ------------------------------------------------------------------ LLM usage
def record_usage(run_id: str | None, node: str, model: str, prompt_tokens: int | None,
                 completion_tokens: int | None, latency_ms: int, ok: bool, error: str | None = None,
                 provider: str = "cloud", route_reason: str | None = None) -> None:
    with connect("memory") as conn:
        conn.execute("INSERT INTO llm_usage (run_id, node, model, prompt_tokens, completion_tokens, latency_ms, ok, "
                     "error, provider, route_reason) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                     (run_id, node, model, prompt_tokens, completion_tokens, latency_ms, ok, (error or "")[:500] or None,
                      provider, (route_reason or "")[:300] or None))


def run_usage(run_id: str) -> dict:
    """Totals plus the cloud/local split (calls counted when they returned; failed attempts are in llm_usage too)."""
    with connect("memory") as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT count(*) AS calls, coalesce(sum(prompt_tokens), 0) AS prompt_tokens, "
                    "coalesce(sum(completion_tokens), 0) AS completion_tokens, coalesce(sum(latency_ms), 0) AS llm_ms, "
                    "count(*) FILTER (WHERE provider = 'cloud' AND ok) AS cloud_calls, "
                    "count(*) FILTER (WHERE provider = 'local' AND ok) AS local_calls, "
                    "count(*) FILTER (WHERE NOT ok) AS failed_calls, "
                    "coalesce(sum(prompt_tokens + completion_tokens) FILTER (WHERE provider = 'cloud'), 0) AS cloud_tokens, "
                    "coalesce(sum(prompt_tokens + completion_tokens) FILTER (WHERE provider = 'local'), 0) AS local_tokens, "
                    "coalesce(sum(latency_ms) FILTER (WHERE provider = 'local'), 0) AS local_ms "
                    "FROM llm_usage WHERE run_id = %s", (run_id,))
        return cur.fetchone()


def cloud_tokens_since_midnight() -> int:
    with connect("memory") as conn:
        return conn.execute("SELECT coalesce(sum(prompt_tokens + completion_tokens), 0) FROM llm_usage "
                            "WHERE provider = 'cloud' AND ts >= date_trunc('day', now())").fetchone()[0]


# ------------------------------------------------------------------ tuning memory
def remember(run_id: str, query_key: str, version: int, table: str, fp_before: str, fp_after: str,
             outcome: str, lesson: str, change_kind: str | None = None, change: dict | None = None,
             speedup: float | None = None, baseline_ms: float | None = None, candidate_ms: float | None = None,
             failed_checks: list[str] | None = None) -> None:
    with connect("memory") as conn:
        conn.execute(
            "INSERT INTO tuning_outcomes (namespace, run_id, query_key, query_version, table_name, fingerprint_before, "
            "fingerprint_after, outcome, change_kind, change, speedup, baseline_ms, candidate_ms, failed_checks, lesson) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (get_settings().memory_namespace, run_id, query_key, version, table, fp_before, fp_after, outcome,
             change_kind, Jsonb(change or {}), speedup, baseline_ms, candidate_ms, failed_checks or [], lesson))


def recall(current_fingerprints: dict[str, str], limit_per_table: int = 6) -> list[dict[str, Any]]:
    """Past outcomes for these tables. Looked up by table (not by exact fingerprint, which changes
    whenever an approved index lands) and flagged with whether the schema still matches."""
    out = []
    with connect("memory") as conn, conn.cursor(row_factory=dict_row) as cur:
        for table, fp in current_fingerprints.items():
            # Provenance: an outcome counts only if it was written by a run recorded in this namespace.
            cur.execute("SELECT t.*, EXISTS (SELECT 1 FROM runs r WHERE r.run_id = t.run_id AND "
                        "coalesce(r.config->>'namespace', 'app') = t.namespace) AS has_run "
                        "FROM tuning_outcomes t WHERE t.namespace = %s AND t.table_name = %s "
                        "ORDER BY t.created_at DESC LIMIT %s", (get_settings().memory_namespace, table, limit_per_table))
            for r in cur.fetchall():
                # fingerprint_after == fingerprint_before when nothing was applied (failed/rejected runs)
                r["schema_status"] = "same schema" if r["fingerprint_after"] == fp else "schema changed since"
                out.append(r)
    return out


def history(table: str | None = None, limit: int = 100) -> list[dict]:
    with connect("memory") as conn, conn.cursor(row_factory=dict_row) as cur:
        ns = get_settings().memory_namespace
        if table:
            cur.execute("SELECT * FROM tuning_outcomes WHERE namespace = %s AND table_name = %s "
                        "ORDER BY created_at DESC LIMIT %s", (ns, table, limit))
        else:
            cur.execute("SELECT * FROM tuning_outcomes WHERE namespace = %s ORDER BY created_at DESC LIMIT %s",
                        (ns, limit))
        return cur.fetchall()
