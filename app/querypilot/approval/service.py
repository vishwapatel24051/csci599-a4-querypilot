"""Human-in-the-loop approval + the executor: the ONLY code path that changes the target.

* An approval record binds the exact change (SHA-256 of its canonical JSON), the target database,
  the schema hash and the run ID. It lives in the target DB (schema qp, owned by executor).
* A token is issued when the reviewer opens the form; only its HMAC is stored, so the raw token
  exists only in the reviewer's browser. Opening the form again rotates it (older tokens die).
* apply(): in ONE transaction — lock the approval row, check token/status/expiry/bindings, re-validate
  every statement, mark the token used, run the DDL / insert the new saved-query version, commit.
  A retried or replayed approval finds used_at set and is refused; the refusal is logged.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ..config import get_settings
from ..db import connect
from ..guardrails.validator import validate_index, validate_query, validate_rewrite
from ..tools.inspector import explain, load_catalog


class Refused(Exception):
    pass


@dataclass
class Decision:
    status: str          # applied | rejected | refused
    reason: str
    approval_id: int
    applied: list[str] | None = None
    new_version: int | None = None


def _hmac(token: str) -> str:
    secret = get_settings().approval_secret
    if not secret:
        raise RuntimeError("APPROVAL_SECRET is not set")
    return hmac.new(secret.encode(), token.encode(), hashlib.sha256).hexdigest()


def canonical(change: dict) -> tuple[str, str]:
    text = json.dumps(change, sort_keys=True, separators=(",", ":"))
    return text, hashlib.sha256(text.encode()).hexdigest()


def change_kind(change: dict) -> str:
    has_idx, has_rw = bool(change.get("indexes")), bool(change.get("rewrite"))
    return "index_and_rewrite" if has_idx and has_rw else "create_index" if has_idx else "rewrite"


# ------------------------------------------------------------------ saved queries (executor role)
def latest_query(query_key: str) -> dict | None:
    with connect("executor") as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT * FROM qp.saved_queries WHERE query_key = %s ORDER BY version DESC LIMIT 1", (query_key,))
        return cur.fetchone()


def get_query(query_key: str, version: int) -> dict | None:
    with connect("executor") as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT * FROM qp.saved_queries WHERE query_key = %s AND version = %s", (query_key, version))
        return cur.fetchone()


def list_queries() -> list[dict]:
    with connect("executor") as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT DISTINCT ON (query_key) * FROM qp.saved_queries ORDER BY query_key, version DESC")
        latest = cur.fetchall()
        cur.execute("SELECT query_key, version, source, created_by, created_at, sql_text, approval_id "
                    "FROM qp.saved_queries ORDER BY query_key, version")
        versions = cur.fetchall()
    for q in latest:
        q["versions"] = [v for v in versions if v["query_key"] == q["query_key"]]
    return latest


def check_with_planner(conn, sql: str, catalog) -> None:
    """Let PostgreSQL plan the query WITHOUT running it (plain EXPLAIN, read-only role), so a misspelled column, an
    ambiguous name or a value of the wrong type is refused when the query is saved instead of failing later in a run.
    Only errors in the query itself are refused (SQLSTATE classes 42 and 22); anything else (e.g. the database being
    down) propagates. Errors that appear only when rows are read, such as division by zero, still surface in the run."""
    try:
        conn.execute("SET statement_timeout = '5s'")
        explain(conn, sql, catalog, analyze=False)
    except (psycopg.errors.ProgrammingError, psycopg.errors.DataError) as e:
        d = e.diag
        msg = d.message_primary or str(e).splitlines()[0]
        raise Refused(f"PostgreSQL: {msg}" + (f" ({d.message_hint})" if d.message_hint else "")) from None


def save_user_query(query_key: str, title: str, sql: str, author: str) -> dict:
    """Pasting a query saves it as a new version (validated, then planned by PostgreSQL). Not an LLM path."""
    with connect("agent_ro") as conn:
        catalog, _ = load_catalog(conn)
        v = validate_query(sql, catalog)
        if not v:
            raise Refused("; ".join(v.errors))
        check_with_planner(conn, sql, catalog)
    with connect("executor", autocommit=False) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT coalesce(max(version), 0) + 1 AS v FROM qp.saved_queries WHERE query_key = %s", (query_key,))
        ver = cur.fetchone()["v"]
        cur.execute("INSERT INTO qp.saved_queries (query_key, version, title, sql_text, sql_sha256, source, created_by) "
                    "VALUES (%s, %s, %s, %s, %s, 'user', %s) RETURNING *",
                    (query_key, ver, title, sql.strip(), hashlib.sha256(sql.strip().encode()).hexdigest(), author))
        row = cur.fetchone()
        conn.commit()
    return row


# ------------------------------------------------------------------ approvals
def create_approval(run_id: str, query_key: str, base_version: int, change: dict, schema_hash: str,
                    summary: dict) -> int:
    text, digest = canonical(change)
    placeholder = _hmac(secrets.token_urlsafe(32))          # unusable until a token is issued
    with connect("executor") as conn:
        db = conn.execute("SELECT current_database()").fetchone()[0]
        row = conn.execute(
            "INSERT INTO qp.approvals (run_id, token_hmac, change_kind, change_sql, sql_sha256, target_db, "
            "schema_sha256, query_key, base_version, summary) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
            (run_id, placeholder, change_kind(change), text, digest, db, schema_hash, query_key, base_version,
             Jsonb(json.loads(json.dumps(summary, default=str))))).fetchone()
    return row[0]


def issue_token(approval_id: int) -> str | None:
    token = secrets.token_urlsafe(32)
    with connect("executor") as conn:
        row = conn.execute("UPDATE qp.approvals SET token_hmac = %s WHERE id = %s AND status = 'pending' "
                           "AND used_at IS NULL AND expires_at > now() RETURNING id",
                           (_hmac(token), approval_id)).fetchone()
    return token if row else None


def get_approval(approval_id: int) -> dict | None:
    with connect("executor") as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT id, run_id, change_kind, change_sql, sql_sha256, target_db, schema_sha256, query_key, "
                    "base_version, summary, status, created_at, expires_at, decided_at, decided_by, used_at, "
                    "applied_object FROM qp.approvals WHERE id = %s", (approval_id,))
        row = cur.fetchone()
        if row:
            cur.execute("SELECT outcome, reason, attempted_at FROM qp.approval_attempts WHERE approval_id = %s "
                        "ORDER BY id", (approval_id,))
            row["attempts"] = cur.fetchall()
            row["change"] = json.loads(row["change_sql"])
    return row


def list_approvals(status: str | None = None) -> list[dict]:
    with connect("executor") as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT id, run_id, change_kind, query_key, base_version, status, created_at, decided_by, used_at "
                    "FROM qp.approvals WHERE (%s::text IS NULL OR status = %s) ORDER BY id DESC LIMIT 200",
                    (status, status))
        return cur.fetchall()


def _log_attempt(approval_id: int, outcome: str, reason: str) -> None:
    with connect("executor") as conn:
        conn.execute("INSERT INTO qp.approval_attempts (approval_id, outcome, reason) VALUES (%s, %s, %s)",
                     (approval_id, outcome, reason[:1000]))


def _check(row: dict | None, token: str) -> None:
    if row is None:
        raise Refused("no such approval")
    if not hmac.compare_digest(row["token_hmac"], _hmac(token or "")):
        raise Refused("token does not match this approval (wrong, rotated or forged token)")
    if row["used_at"] is not None or row["status"] != "pending":
        raise Refused(f"approval already used (status {row['status']}); a token works once")
    if row["expired"]:
        raise Refused("approval expired")


def precheck(approval_id: int, token: str) -> str | None:
    """Cheap pre-check before resuming a paused graph (no lock, nothing consumed). Returns a refusal
    reason (and logs it) or None. The executor repeats the full check inside its transaction."""
    with connect("executor") as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT *, expires_at <= now() AS expired FROM qp.approvals WHERE id = %s", (approval_id,))
        row = cur.fetchone()
    try:
        _check(row, token)
        return None
    except Refused as e:
        _log_attempt(approval_id, "refused", str(e))
        return str(e)


def apply(approval_id: int, token: str, reviewer: str) -> Decision:
    reviewer = (reviewer or "").strip()[:80] or "reviewer"
    try:
        with connect("executor", autocommit=False) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT *, expires_at <= now() AS expired FROM qp.approvals WHERE id = %s FOR UPDATE",
                            (approval_id,))
                row = cur.fetchone()
                _check(row, token)
                # Re-check every binding inside the transaction.
                if hashlib.sha256(row["change_sql"].encode()).hexdigest() != row["sql_sha256"]:
                    raise Refused("change text does not match its bound SHA-256")
                cur.execute("SELECT current_database() AS db")
                if cur.fetchone()["db"] != row["target_db"]:
                    raise Refused("approval is bound to a different database")
                catalog, _ = load_catalog(conn)
                if catalog.schema_hash() != row["schema_sha256"]:
                    raise Refused("schema changed since this change was tested (schema hash mismatch); re-run the agent")
                change = json.loads(row["change_sql"])
                for ddl in change.get("indexes", []):
                    v = validate_index(ddl, catalog)
                    if not v:
                        raise Refused(f"index failed re-validation: {v.errors}")
                rw = change.get("rewrite")
                base = None
                if rw:
                    cur.execute("SELECT * FROM qp.saved_queries WHERE query_key = %s ORDER BY version DESC LIMIT 1",
                                (row["query_key"],))
                    base = cur.fetchone()
                    if base is None or base["version"] != row["base_version"]:
                        raise Refused("saved query has a newer version than the one tested")
                    v = validate_rewrite(base["sql_text"], rw["sql"], rw["kind"], catalog)
                    if not v:
                        raise Refused(f"rewrite failed re-validation: {v.errors}")
                # Consume the token first (same transaction as the change).
                cur.execute("UPDATE qp.approvals SET status = 'applied', used_at = now(), decided_at = now(), "
                            "decided_by = %s WHERE id = %s AND used_at IS NULL", (reviewer, approval_id))
                if cur.rowcount != 1:
                    raise Refused("token already consumed")
                applied = []
                for ddl in change.get("indexes", []):
                    cur.execute(ddl)
                    applied.append(validate_index(ddl, catalog).info["name"])
                new_version = None
                if rw:
                    new_version = base["version"] + 1
                    cur.execute(
                        "INSERT INTO qp.saved_queries (query_key, version, title, sql_text, sql_sha256, source, "
                        "approval_id, created_by) VALUES (%s,%s,%s,%s,%s,'approved_rewrite',%s,%s)",
                        (row["query_key"], new_version, base["title"], rw["sql"],
                         hashlib.sha256(rw["sql"].encode()).hexdigest(), approval_id, reviewer))
                    applied.append(f"{row['query_key']} v{new_version}")
                cur.execute("UPDATE qp.approvals SET applied_object = %s WHERE id = %s", (", ".join(applied), approval_id))
                cur.execute("INSERT INTO qp.approval_attempts (approval_id, outcome, reason) VALUES (%s, 'applied', %s)",
                            (approval_id, f"applied by {reviewer}: {', '.join(applied)}"))
            conn.commit()
        return Decision("applied", "applied in one transaction with token consumption", approval_id, applied, new_version)
    except Refused as e:
        _log_attempt(approval_id, "refused", str(e))
        return Decision("refused", str(e), approval_id)


def reject(approval_id: int, token: str, reviewer: str) -> Decision:
    reviewer = (reviewer or "").strip()[:80] or "reviewer"
    try:
        with connect("executor", autocommit=False) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT *, expires_at <= now() AS expired FROM qp.approvals WHERE id = %s FOR UPDATE",
                            (approval_id,))
                _check(cur.fetchone(), token)
                cur.execute("UPDATE qp.approvals SET status = 'rejected', used_at = now(), decided_at = now(), "
                            "decided_by = %s WHERE id = %s", (reviewer, approval_id))
                cur.execute("INSERT INTO qp.approval_attempts (approval_id, outcome, reason) VALUES (%s, 'rejected', %s)",
                            (approval_id, f"rejected by {reviewer}"))
            conn.commit()
        return Decision("rejected", "rejected; target unchanged", approval_id)
    except Refused as e:
        _log_attempt(approval_id, "refused", str(e))
        return Decision("refused", str(e), approval_id)
