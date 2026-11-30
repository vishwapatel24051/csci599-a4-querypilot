"""Agentic RAG building blocks: search, catalog facts, and citation verification.

The *agent* decides what to search for and whether results are good enough (graph nodes
`retrieve` and `grade`, at most 3 rounds). This module only executes those decisions:
* search(): full-text search over the version-matched PostgreSQL docs snapshot (docs_chunks);
* catalog_facts(): live facts from the inspector (schema, indexes, redacted pg_stats) as citable items;
* verify_citations(): a citation survives only if it was retrieved in this run, matches the
  server's major version, and passes a light lexical support check against the cited text.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from psycopg.rows import dict_row

from ..db import connect

SNAPSHOT_DIRS = [Path("/app/docs_snapshot"), Path(__file__).resolve().parents[3] / "docs_snapshot"]
_STOP = set("""a an and are as at be by can for from has have if in into is it its of on or that the their then
there these this to was were will with without not no than when which while use used using only also may
must should would could query queries index indexes column columns table tables row rows""".split())


_SNAPSHOT_HASHES: dict[int, dict[str, str]] = {}


def _snapshot_rows(version: int) -> list[dict]:
    path = next((d / f"pg{version}" / "chunks.jsonl" for d in SNAPSHOT_DIRS if (d / f"pg{version}" / "chunks.jsonl").exists()), None)
    if path is None:
        raise FileNotFoundError(f"no docs snapshot for PostgreSQL {version}")
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def snapshot_hashes(version: int) -> dict[str, str]:
    """chunk_id -> SHA-256 of the body, from the snapshot committed in git (the source of truth)."""
    if version not in _SNAPSHOT_HASHES:
        _SNAPSHOT_HASHES[version] = {r["chunk_id"]: r["sha256"] for r in _snapshot_rows(version)}
    return _SNAPSHOT_HASHES[version]


def integrity_ok(item: dict) -> bool:
    """Source verification: a docs chunk is usable only if it is in the committed snapshot and its body
    still hashes to the committed SHA-256 (blocks injected or tampered chunks in the database)."""
    expected = snapshot_hashes(int(item["version"])).get(item["chunk_id"])
    return expected is not None and hashlib.sha256(item["body"].encode()).hexdigest() == expected


def load_snapshot(version: int) -> int:
    """Load docs_snapshot/pg<version>/chunks.jsonl into the memory DB (idempotent upsert)."""
    rows = _snapshot_rows(version)
    _SNAPSHOT_HASHES[version] = {r["chunk_id"]: r["sha256"] for r in rows}
    with connect("memory") as conn, conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO docs_chunks (chunk_id, source, version, page, url, section, title, body, sha256) "
            "VALUES (%(chunk_id)s, %(source)s, %(version)s, %(page)s, %(url)s, %(section)s, %(title)s, %(body)s, "
            "%(sha256)s) ON CONFLICT (chunk_id) DO UPDATE SET body = EXCLUDED.body, title = EXCLUDED.title, "
            "url = EXCLUDED.url, sha256 = EXCLUDED.sha256", rows)
    return len(rows)


def search(query: str, version: int, k: int = 4, exclude: set[str] | None = None) -> list[dict]:
    """Ranked full-text search. Falls back to OR-matching when the AND query finds nothing."""
    exclude = exclude or set()
    terms = [t for t in re.findall(r"[a-z0-9_]+", query.lower()) if t not in _STOP and len(t) > 2]
    with connect("memory") as conn, conn.cursor(row_factory=dict_row) as cur:
        for tsq, arg in (("websearch_to_tsquery('english', %s)", query),
                         ("to_tsquery('english', %s)", " | ".join(terms) or "postgres")):
            cur.execute(
                f"SELECT chunk_id, version, page, url, section, title, body, "
                f"ts_rank_cd(tsv, q) AS rank FROM docs_chunks, {tsq} q "
                f"WHERE version = %s AND tsv @@ q AND NOT (chunk_id = ANY(%s)) ORDER BY rank DESC, chunk_id LIMIT %s",
                (arg, version, list(exclude), k))
            rows = cur.fetchall()
            if rows:
                break
    for r in rows:
        r["kind"] = "doc"
        r["rank"] = round(float(r["rank"]), 4)
        r["integrity_ok"] = integrity_ok(r)
    return rows


def catalog_facts(inspection: dict) -> list[dict]:
    """Live catalog facts as citable items (ids start with catalog:)."""
    facts = []
    v = inspection["server_version_num"]
    facts.append({"chunk_id": "catalog:server", "kind": "catalog", "version": v // 10000,
                  "title": "Server settings",
                  "body": f"PostgreSQL server_version_num {v}; database time zone {inspection['timezone']} "
                          f"(fixed at the database level for every session); database collation "
                          f"{inspection.get('collation') or 'unknown'} (LC_COLLATE)."})
    for t, s in inspection["schema"].items():
        facts.append({"chunk_id": f"catalog:{t}:columns", "kind": "catalog", "version": v // 10000,
                      "title": f"Columns of {t}",
                      "body": f"Table {t} (~{s['rows']} rows) columns: " +
                              ", ".join(f"{c} {ty}" for c, ty in s["columns"].items()) +
                              f". Unique keys: {s['unique_keys']}."})
        facts.append({"chunk_id": f"catalog:{t}:indexes", "kind": "catalog", "version": v // 10000,
                      "title": f"Indexes on {t}",
                      "body": f"Existing indexes on {t}: " + ("; ".join(s["indexes"].values()) or "none") + "."})
    for st in inspection["stats"]:
        lits = st["mcv_for_query_literals"]
        facts.append({"chunk_id": f"catalog:{st['table']}.{st['column']}:stats", "kind": "catalog",
                      "version": v // 10000, "title": f"pg_stats for {st['table']}.{st['column']}",
                      "body": f"pg_stats {st['table']}.{st['column']}: null_frac {st['null_frac']}, n_distinct "
                              f"{st['n_distinct']}, correlation {st['correlation']}, most-common-values count "
                              f"{st['mcv_count']}, top MCV frequency {st['top_mcv_freq']}"
                              + (f", frequency of query literals {lits}" if lits else "") + "."})
    return facts


def search_facts(query: str, facts: list[dict], k: int = 3, exclude: set[str] | None = None) -> list[dict]:
    exclude = exclude or set()
    terms = {t for t in re.findall(r"[a-z0-9_.]+", query.lower()) if len(t) > 2 and t not in _STOP}
    scored = []
    for f in facts:
        if f["chunk_id"] in exclude:
            continue
        text = (f["title"] + " " + f["body"] + " " + f["chunk_id"]).lower()
        score = sum(1 for t in terms if t in text)
        if score:
            scored.append((score, f))
    scored.sort(key=lambda x: (-x[0], x[1]["chunk_id"]))
    return [dict(f, rank=s) for s, f in scored[:k]]


def _content_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z_][a-z0-9_]+", text.lower()) if len(w) > 3 and w not in _STOP}


def verify_citations(citations: list[dict], retrieved: dict[str, dict], server_major: int) -> tuple[list[dict], list[dict]]:
    """citations: [{"id": ..., "claim": ...}]. Returns (kept, dropped-with-reason)."""
    kept, dropped = [], []
    for c in citations or []:
        cid, claim = str(c.get("id", "")), str(c.get("claim", ""))
        item = retrieved.get(cid)
        if item is None:
            dropped.append({**c, "reason": "not in the retrieved set for this run"})
            continue
        if int(item.get("version", server_major)) != server_major:
            dropped.append({**c, "reason": f"version {item.get('version')} != server {server_major}"})
            continue
        claim_words = _content_words(claim)
        overlap = claim_words & _content_words(item["title"] + " " + item["body"])
        if len(overlap) < 2 and (not claim_words or len(overlap) / len(claim_words) < 0.25):
            dropped.append({**c, "reason": f"claim not supported by the cited text (shared terms: {sorted(overlap)})"})
            continue
        kept.append({**c, "title": item["title"], "url": item.get("url"), "kind": item["kind"],
                     "support_terms": sorted(overlap)[:8]})
    return kept, dropped
