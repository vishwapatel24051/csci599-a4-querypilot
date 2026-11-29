"""Build the version-matched PostgreSQL documentation snapshot used by the retriever.

Fetches a fixed list of PostgreSQL 18 manual pages from postgresql.org, splits them into section
chunks (each keeps its #anchor so citations link to the exact section), and writes
docs_snapshot/pg18/chunks.jsonl + manifest.json (URL, fetch time, SHA-256 of each page).
The PostgreSQL documentation is distributed under the PostgreSQL License; the legal notice page
is saved next to the snapshot (docs_snapshot/pg18/LEGALNOTICE.txt).

Usage: .venv/bin/python scripts/fetch_docs.py
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import time
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

VERSION = 18
BASE = f"https://www.postgresql.org/docs/{VERSION}/"
OUT = Path(__file__).resolve().parents[1] / "docs_snapshot" / f"pg{VERSION}"
PAGES = [
    "indexes-intro", "indexes-types", "indexes-multicolumn", "indexes-ordering", "indexes-bitmap-scans",
    "indexes-unique", "indexes-expressional", "indexes-partial", "indexes-index-only-scans", "indexes-examine",
    "using-explain", "planner-stats", "planner-stats-details", "row-estimation-examples", "explicit-joins",
    "sql-createindex", "sql-select", "sql-analyze", "sql-explain",
    "functions-datetime", "datatype-datetime", "functions-subquery", "functions-comparisons",
    "queries-limit", "queries-order", "view-pg-stats", "runtime-config-query", "runtime-config-client",
    "xfunc-volatility",
]
MAX_WORDS = 320
SKIP_CLASSES = {"navheader", "navfooter", "toc", "titlepage-nav"}


class _Sections(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.sections: list[dict] = []
        self.cur = None
        self.anchor = ""
        self.in_title = False
        self.title_buf: list[str] = []
        self.skip_depth = 0
        self.div_stack: list[bool] = []
        self.in_pre = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = set((a.get("class") or "").split())
        if tag == "div":
            skip = bool(cls & SKIP_CLASSES)
            self.div_stack.append(skip)
            if skip:
                self.skip_depth += 1
            if a.get("id") and (any(c.startswith(("sect", "refsect", "simplesect")) for c in cls)):
                self.anchor = a["id"]
        if self.skip_depth:
            return
        if tag in ("h1", "h2", "h3", "h4") and "title" in cls:
            self.in_title, self.title_buf = True, []
        elif tag == "a" and "id_link" in cls:
            self.in_title = self.in_title and True
        elif tag == "pre":
            self.in_pre = True
            self._text("\n")
        elif tag in ("p", "li", "tr", "dt", "dd", "br"):
            self._text("\n")

    def handle_endtag(self, tag):
        if tag == "div" and self.div_stack:
            if self.div_stack.pop():
                self.skip_depth -= 1
        if self.skip_depth:
            return
        if tag in ("h1", "h2", "h3", "h4") and self.in_title:
            self.in_title = False
            title = re.sub(r"\s+", " ", "".join(self.title_buf)).replace(" #", "").strip(" #")
            self.cur = {"title": title, "anchor": self.anchor, "text": []}
            self.sections.append(self.cur)
        elif tag == "pre":
            self.in_pre = False
            self._text("\n")

    def handle_data(self, data):
        if self.skip_depth:
            return
        if self.in_title:
            self.title_buf.append(data)
        else:
            self._text(data if self.in_pre else re.sub(r"\s+", " ", data))

    def _text(self, s):
        if self.cur is not None:
            self.cur["text"].append(s)


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "querypilot-docs-snapshot/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8")


def chunk_sections(page: str, html: str) -> list[dict]:
    p = _Sections()
    p.feed(html)
    chunks = []
    for s in p.sections:
        body = re.sub(r"\n\s*\n+", "\n", "".join(s["text"])).strip()
        if len(body.split()) < 12:
            continue
        paras, buf, n = body.split("\n"), [], 0
        parts = []
        for para in paras:
            w = len(para.split())
            if buf and n + w > MAX_WORDS:
                parts.append("\n".join(buf))
                buf, n = [], 0
            buf.append(para)
            n += w
        if buf:
            parts.append("\n".join(buf))
        for i, part in enumerate(parts, 1):
            anchor = s["anchor"]
            chunks.append({
                "chunk_id": f"pg{VERSION}:{page}#{anchor.lower() or 'top'}:{i}",
                "source": "postgresql-docs", "version": VERSION, "page": page,
                "url": f"{BASE}{page}.html" + (f"#{anchor}" if anchor else ""),
                "section": anchor, "title": s["title"], "body": part,
                "sha256": hashlib.sha256(part.encode()).hexdigest(),
            })
    return chunks


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = {"version": VERSION, "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                "base": BASE, "license": "PostgreSQL License (see LEGALNOTICE.txt)", "pages": []}
    all_chunks = []
    for page in PAGES:
        html = fetch(f"{BASE}{page}.html")
        chunks = chunk_sections(page, html)
        all_chunks += chunks
        manifest["pages"].append({"page": page, "url": f"{BASE}{page}.html", "chunks": len(chunks),
                                  "html_sha256": hashlib.sha256(html.encode()).hexdigest()})
        print(f"{page:28s} {len(chunks):3d} chunks")
        time.sleep(0.5)
    legal = fetch(f"{BASE}legalnotice.html")
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", legal.split('id="docContent"', 1)[-1])).strip()
    (OUT / "LEGALNOTICE.txt").write_text(text[:3000] + "\n")
    with open(OUT / "chunks.jsonl", "w") as f:
        for c in all_chunks:
            f.write(json.dumps(c) + "\n")
    manifest["chunks"] = len(all_chunks)
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"{len(all_chunks)} chunks -> {OUT}")


if __name__ == "__main__":
    main()
