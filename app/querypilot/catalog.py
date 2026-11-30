"""Catalog snapshot types shared by the validator, inspector, sandbox and memory.

The validator never talks to a database itself: it is handed a Catalog built by the inspector
(read-only role) so validation is deterministic and unit-testable.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Column:
    name: str
    type: str          # format_type() output, e.g. "timestamp with time zone"
    not_null: bool
    n_distinct: float | None = None   # pg_stats.n_distinct (>0 count, <0 fraction of rows); not in the fingerprint


@dataclass
class Table:
    name: str
    columns: dict[str, Column]
    unique_keys: list[tuple[str, ...]] = field(default_factory=list)   # PK + unique constraints/indexes
    indexes: dict[str, str] = field(default_factory=dict)              # index name -> pg_get_indexdef
    row_estimate: int = 0

    def fingerprint(self) -> str:
        """SHA-256 of the table's columns and index definitions (the memory key from the proposal)."""
        payload = {
            "table": self.name,
            "columns": [[c.name, c.type, c.not_null] for c in sorted(self.columns.values(), key=lambda c: c.name)],
            "indexes": sorted(self.indexes.values()),
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


@dataclass
class Catalog:
    tables: dict[str, Table]
    server_version_num: int = 180000
    db_timezone: str | None = "America/Los_Angeles"
    database: str = "orders_demo"
    collation: str | None = None      # pg_database.datcollate (decides whether a plain B-tree serves LIKE 'x%')

    def schema_hash(self) -> str:
        """Hash over every table fingerprint: approval tokens are bound to this."""
        joined = "|".join(f"{n}:{t.fingerprint()}" for n, t in sorted(self.tables.items()))
        return hashlib.sha256(joined.encode()).hexdigest()

    @property
    def major_version(self) -> int:
        return self.server_version_num // 10000
