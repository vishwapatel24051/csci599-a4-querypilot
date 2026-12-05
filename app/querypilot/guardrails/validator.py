"""Guardrail 1: full parse-tree validation of every SQL statement before it runs.

Uses pglast 8 (libpg_query = PostgreSQL 18's own parser). Every node of the tree is walked.

* Input queries: exactly one SELECT; no data-modifying CTEs, SELECT INTO, FOR UPDATE/SHARE,
  set-returning functions in FROM, parameters, or CURRENT_* values; functions must be on an
  allowlist (so pg_sleep, set_config, nextval, dblink, lo_*, pg_read_file ... are rejected);
  only known application tables; LIMIT/OFFSET needs an ORDER BY that includes a unique key.
* Candidate indexes: one plain B-tree CREATE INDEX (not UNIQUE, not CONCURRENTLY, no options or
  tablespace) named qp_*, on a known table and its columns.
* Candidate rewrites: one of three patterns, each accepted only when its precondition holds.

The validator is pure: it is given a Catalog (built by the read-only inspector) and never connects
to a database, so it is deterministic and unit-tested (tests/test_validator.py).
"""
from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from dataclasses import dataclass, field

from pglast import ast, parse_sql
from pglast.parser import ParseError, scan
from pglast.stream import RawStream

from ..catalog import Catalog

MAX_SQL_CHARS = 20_000

# Deterministic, side-effect-free functions only. Everything else is rejected by default.
SCALAR_FUNCS = {
    "date", "date_trunc", "date_part", "extract", "timezone", "make_date",
    "lower", "upper", "length", "char_length", "substr", "substring", "btrim", "ltrim", "rtrim",
    "left", "right", "concat", "replace", "split_part", "position", "strpos",
    "abs", "round", "floor", "ceil", "ceiling", "trunc", "mod", "greatest", "least",
}
AGG_FUNCS = {"count", "sum", "avg", "min", "max", "bool_and", "bool_or"}
ALLOWED_FUNCS = SCALAR_FUNCS | AGG_FUNCS

ALLOWED_REWRITES = ("date_range", "not_in_to_not_exists", "scalar_subquery_to_left_join")

_FORBIDDEN_NODES: dict[type, str] = {
    ast.InsertStmt: "INSERT (data-modifying statement or CTE)",
    ast.UpdateStmt: "UPDATE (data-modifying statement or CTE)",
    ast.DeleteStmt: "DELETE (data-modifying statement or CTE)",
    ast.MergeStmt: "MERGE (data-modifying statement or CTE)",
    ast.IntoClause: "SELECT INTO (creates a table)",
    ast.LockingClause: "FOR UPDATE/SHARE (takes row locks)",
    ast.RangeFunction: "function call in FROM",
    ast.ParamRef: "bind parameter",
    ast.SQLValueFunction: "CURRENT_*/LOCALTIME value (non-deterministic)",
}
for _name in ("RangeTableFunc", "JsonTable", "RangeTableSample"):
    if hasattr(ast, _name):
        _FORBIDDEN_NODES[getattr(ast, _name)] = _name

_INDEX_NAME_RE = re.compile(r"^qp_[a-z0-9_]{1,55}$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[ T]00:00(?::00(?:\.0+)?)?)?$")
_HAS_ZONE_RE = re.compile(r"(?:[+-]\d{2}(?::?\d{2})?|Z|\s[A-Za-z][A-Za-z_/+-]*)$")

_AND, _OR, _NOT = 0, 1, 2                 # BoolExprType
_EXISTS_SUBLINK, _ANY_SUBLINK, _EXPR_SUBLINK = 0, 2, 4
_JOIN_LEFT = 1
_IS_NOT_NULL = 1                          # NullTestType


@dataclass
class Verdict:
    ok: bool
    errors: list[str] = field(default_factory=list)
    info: dict = field(default_factory=dict)

    def __bool__(self) -> bool:
        return self.ok

    @classmethod
    def fail(cls, *errors: str, **info) -> "Verdict":
        return cls(False, list(errors), dict(info))


# --------------------------------------------------------------------------- tree helpers

def walk(node):
    """Yield every pglast AST node under `node` (depth-first, includes `node`)."""
    if isinstance(node, (list, tuple)):
        for item in node:
            yield from walk(item)
    elif isinstance(node, ast.Node):
        yield node
        for slot in type(node).__slots__:
            yield from walk(getattr(node, slot, None))


def deparse(node) -> str:
    if node is None:
        return ""
    if isinstance(node, (list, tuple)):
        return ", ".join(RawStream()(n) for n in node)
    return RawStream()(node)


def find_comments(sql: str) -> list[str]:
    """Comments are data: pglast drops them from the tree; we surface them for the trace."""
    try:
        return [sql[t.start:t.end + 1] for t in scan(sql) if t.name in ("C_COMMENT", "SQL_COMMENT")]
    except Exception:
        return []


def strip_comments(sql: str) -> str:
    try:
        toks = [t for t in scan(sql) if t.name in ("C_COMMENT", "SQL_COMMENT")]
    except Exception:
        return sql
    out, pos = [], 0
    for t in toks:
        out.append(sql[pos:t.start])
        out.append(" ")
        pos = t.end + 1
    out.append(sql[pos:])
    return "".join(out).strip()


def _names(seq) -> list[str]:
    return [getattr(s, "sval", str(s)) for s in (seq or ())]


def _func_name(fc: ast.FuncCall) -> tuple[list[str], str]:
    parts = [p.lower() for p in _names(fc.funcname)]
    return parts[:-1], parts[-1]


def _col(node) -> tuple[str | None, str] | None:
    """ColumnRef -> (qualifier, column) or None."""
    if isinstance(node, ast.ColumnRef):
        fields = [f for f in _names(node.fields)]
        if len(fields) == 1:
            return None, fields[0].lower()
        if len(fields) == 2:
            return fields[0].lower(), fields[1].lower()
    return None


def _conjuncts(where) -> list:
    if where is None:
        return []
    if isinstance(where, ast.BoolExpr) and where.boolop == _AND:
        out = []
        for a in where.args:
            out.extend(_conjuncts(a))
        return out
    return [where]


def _op(node) -> str | None:
    if isinstance(node, ast.A_Expr) and node.kind == 0 and node.name:
        return _names(node.name)[-1]
    return None


def _from_tables(from_clause) -> list[tuple[str, str]] | None:
    """[(alias, relname)] for RangeVars in FROM (through joins). None if FROM has subselects."""
    out: list[tuple[str, str]] = []

    def visit(n) -> bool:
        if isinstance(n, ast.RangeVar):
            alias = n.alias.aliasname.lower() if n.alias else n.relname.lower()
            out.append((alias, n.relname.lower()))
            return True
        if isinstance(n, ast.JoinExpr):
            return visit(n.larg) and visit(n.rarg)
        return False

    for item in from_clause or ():
        if not visit(item):
            return None
    return out


# --------------------------------------------------------------------------- input queries

def parse_one(sql: str):
    if not sql or not sql.strip():
        raise ValueError("empty SQL")
    if len(sql) > MAX_SQL_CHARS:
        raise ValueError(f"SQL longer than {MAX_SQL_CHARS} characters")
    try:
        stmts = parse_sql(sql)
    except ParseError as e:
        raise ValueError(f"parse error: {e}") from None
    if len(stmts) != 1:
        raise ValueError(f"exactly one statement is allowed (got {len(stmts)})")
    return stmts[0].stmt


def validate_query(sql: str, catalog: Catalog) -> Verdict:
    """Validate a user query or a rewritten query (both must be a single safe SELECT)."""
    try:
        stmt = parse_one(sql)
    except ValueError as e:
        return Verdict.fail(str(e))
    if not isinstance(stmt, ast.SelectStmt):
        return Verdict.fail(f"only SELECT is allowed (got {type(stmt).__name__})")
    if stmt.valuesLists:
        return Verdict.fail("VALUES lists are not supported")

    errors: list[str] = []
    cte_names: set[str] = set()
    for node in walk(stmt):
        if isinstance(node, ast.CommonTableExpr):
            cte_names.add(node.ctename.lower())
    tables: set[str] = set()

    for node in walk(stmt):
        for typ, why in _FORBIDDEN_NODES.items():
            if isinstance(node, typ):
                errors.append(f"forbidden: {why}")
        if isinstance(node, ast.FuncCall):
            schema, name = _func_name(node)
            if schema and schema != ["pg_catalog"]:
                errors.append(f"function schema not allowed: {'.'.join(schema + [name])}")
            elif name not in ALLOWED_FUNCS:
                errors.append(f"function not on allowlist: {name}()")
            if node.over is not None:
                errors.append(f"window functions are not supported: {name}() OVER")
        elif isinstance(node, ast.RangeVar):
            rel = node.relname.lower()
            if node.schemaname and node.schemaname.lower() != "public":
                errors.append(f"schema not allowed: {node.schemaname}.{node.relname}")
            elif rel in cte_names and not node.schemaname:
                pass
            elif rel not in catalog.tables:
                errors.append(f"unknown or non-application table: {node.relname}")
            else:
                tables.add(rel)
        elif isinstance(node, ast.SelectStmt) and (node.limitCount is not None or node.limitOffset is not None):
            if not node.sortClause:
                errors.append("LIMIT/OFFSET requires ORDER BY with a unique tie-breaker")
            elif not _ordering_is_total(node, catalog, cte_names):
                errors.append("LIMIT/OFFSET requires the ORDER BY to include a unique key "
                              "(add a unique tie-breaker such as id)")

    info = {
        "tables": sorted(tables),
        "has_order_by": bool(stmt.sortClause),
        "has_limit": stmt.limitCount is not None or stmt.limitOffset is not None,
        "comments": find_comments(sql),
    }
    errors = list(dict.fromkeys(errors))
    return Verdict(not errors, errors, info)


def _ordering_is_total(sel: ast.SelectStmt, catalog: Catalog, cte_names: set[str]) -> bool:
    sort_exprs = []
    for sb in sel.sortClause or ():
        node = sb.node
        if isinstance(node, ast.A_Const) and isinstance(node.val, ast.Integer):   # ORDER BY 2
            idx = node.val.ival - 1
            if 0 <= idx < len(sel.targetList or ()):
                node = sel.targetList[idx].val
        sort_exprs.append(node)
    sort_cols = {c for c in (_col(n) for n in sort_exprs) if c}
    sort_text = {deparse(n) for n in sort_exprs}

    if sel.groupClause:
        return all(deparse(g) in sort_text or (_col(g) and _col(g)[1] in {c for _, c in sort_cols})
                   for g in sel.groupClause)
    if not sel.fromClause:
        return True
    has_agg = any(isinstance(n, ast.FuncCall) and _func_name(n)[1] in AGG_FUNCS
                  for t in sel.targetList or () for n in walk(t))
    if has_agg:
        return True   # aggregate without GROUP BY -> one row
    tables = _from_tables(sel.fromClause)
    if tables is None:
        return False
    for alias, rel in tables:
        if rel in cte_names or rel not in catalog.tables:
            return False
        keys = catalog.tables[rel].unique_keys
        covered = any(
            all(any(c == k and (q is None or q in (alias, rel)) for q, c in sort_cols) for k in key)
            for key in keys
        )
        if not covered:
            return False
    return True


# --------------------------------------------------------------------------- candidate indexes

CATEGORY_MAX_DISTINCT = 50   # a column with at most this many distinct values is a category (status, region)


def _is_category(col) -> bool:
    if col.type == "boolean":
        return True
    return col.n_distinct is not None and 0 < col.n_distinct <= CATEGORY_MAX_DISTINCT


def pinned_search_values(nodes, table) -> list[str]:
    """Comparisons in an index predicate/expression that fix a constant on a many-valued column.

    Such an index serves only the literal in the query (WHERE email LIKE 'shared31%' helps 'shared31%' and nothing
    else), so it does not fix the query: the next call with another customer, date or prefix gets no benefit.
    Constants on small categories (status = 'refunded', a boolean) and IS [NOT] NULL tests stay allowed."""
    found = []
    for n in walk(nodes):
        if not isinstance(n, ast.A_Expr):
            continue
        inner = list(walk([n.lexpr, n.rexpr]))
        if not any(isinstance(x, ast.A_Const) for x in inner):
            continue
        cols = {c[1] for c in (_col(x) for x in inner) if c}
        many = sorted(c for c in cols if c in table.columns and not _is_category(table.columns[c]))
        if many:
            found.append(f"{deparse(n)} (on {', '.join(many)})")
    return found


_BARE_NAME = re.compile(r'\s*"?[A-Za-z_][\w.$]*"?\s*;?\s*')


def validate_index(sql: str, catalog: Catalog) -> Verdict:
    try:
        stmt = parse_one(sql)
    except ValueError as e:
        if _BARE_NAME.fullmatch(sql or ""):     # a model returned only the index name: say exactly what is missing
            return Verdict.fail(f"{e}: this is only an index name, not a statement; write the full statement, "
                                "for example CREATE INDEX qp_name ON table (column)")
        return Verdict.fail(str(e))
    if not isinstance(stmt, ast.IndexStmt):
        return Verdict.fail(f"only CREATE INDEX is allowed as a schema change (got {type(stmt).__name__})")
    errors: list[str] = []
    if (stmt.accessMethod or "btree").lower() != "btree":
        errors.append(f"only B-tree indexes are allowed (got {stmt.accessMethod})")
    if stmt.concurrent:
        errors.append("CREATE INDEX CONCURRENTLY is not allowed (the change must run in one transaction)")
    if stmt.unique:
        errors.append("UNIQUE indexes are not allowed (they can reject writes)")
    if stmt.tableSpace:
        errors.append("TABLESPACE is not allowed")
    if stmt.options:
        errors.append("index storage options (WITH ...) are not allowed")
    if not stmt.idxname or not _INDEX_NAME_RE.match(stmt.idxname):
        errors.append("index name must match qp_[a-z0-9_]+ (max 58 chars)")
    rel = stmt.relation.relname.lower()
    if stmt.relation.schemaname and stmt.relation.schemaname.lower() != "public":
        errors.append(f"schema not allowed: {stmt.relation.schemaname}")
    table = catalog.tables.get(rel)
    if table is None:
        errors.append(f"unknown table: {stmt.relation.relname}")
        return Verdict(False, errors)
    key_cols: list[str] = []
    for elem in stmt.indexParams or ():
        if elem.name:
            if elem.name.lower() not in table.columns:
                errors.append(f"unknown column {rel}.{elem.name}")
            key_cols.append(elem.name.lower())
        else:
            key_cols.append(deparse(elem.expr))
    if not key_cols or len(key_cols) > 6:
        errors.append("an index needs 1-6 key columns")
    include = [e.name.lower() for e in stmt.indexIncludingParams or () if e.name]
    if len(include) > 4:
        errors.append("at most 4 INCLUDE columns")
    for c in include:
        if c not in table.columns:
            errors.append(f"unknown INCLUDE column {rel}.{c}")
    for node in walk([stmt.indexParams, stmt.whereClause]):
        if isinstance(node, ast.FuncCall):
            schema, name = _func_name(node)
            if (schema and schema != ["pg_catalog"]) or name not in SCALAR_FUNCS:
                errors.append(f"function not allowed in an index: {name}()")
        elif isinstance(node, ast.ColumnRef):
            c = _col(node)
            if c and c[1] not in table.columns:
                errors.append(f"unknown column {rel}.{c[1]}")
        elif isinstance(node, (ast.SubLink, ast.ParamRef, ast.SQLValueFunction)):
            errors.append(f"not allowed in an index: {type(node).__name__}")
    for p in pinned_search_values([stmt.whereClause] + [e.expr for e in stmt.indexParams or () if e.expr], table):
        errors.append(f"index fixes one search value {p}: it would only help this literal, not the query for other "
                      "values; index the column so every value is served")
    existing = {d.split(" USING ", 1)[-1] for d in table.indexes.values()}
    normalized = deparse(stmt).split(" USING ", 1)[-1] if " USING " in deparse(stmt) else None
    info = {"table": rel, "name": stmt.idxname, "key_columns": key_cols, "include": include,
            "partial": stmt.whereClause is not None}
    if normalized and normalized in existing:
        errors.append("an identical index already exists")
    errors = list(dict.fromkeys(errors))
    return Verdict(not errors, errors, info)


# --------------------------------------------------------------------------- candidate rewrites

def validate_rewrite(original_sql: str, rewritten_sql: str, kind: str, catalog: Catalog) -> Verdict:
    if kind not in ALLOWED_REWRITES:
        return Verdict.fail(f"rewrite kind not allowed: {kind!r} (allowed: {', '.join(ALLOWED_REWRITES)})")
    v = validate_query(rewritten_sql, catalog)
    if not v:
        return Verdict.fail(*[f"rewritten query: {e}" for e in v.errors])
    orig = parse_one(original_sql)
    new = parse_one(rewritten_sql)
    checker = {
        "date_range": _check_date_range,
        "not_in_to_not_exists": _check_not_in,
        "scalar_subquery_to_left_join": _check_scalar_subquery,
    }[kind]
    errors, info = checker(orig, new, catalog)
    return Verdict(not errors, errors, {**v.info, **info, "kind": kind})


def _same_outside(orig, new, slots) -> list[str]:
    diffs = [s for s in slots if deparse(getattr(orig, s)) != deparse(getattr(new, s))]
    return [f"the rewrite may only change the pattern; it also changed: {', '.join(diffs)}"] if diffs else []


_OUTER_SLOTS_EXCEPT_WHERE = ("targetList", "fromClause", "groupClause", "havingClause", "sortClause",
                             "limitCount", "limitOffset", "distinctClause", "withClause")


def _type_of(catalog: Catalog, tables: list[tuple[str, str]], col: tuple[str | None, str]):
    q, c = col
    hits = [catalog.tables[rel] for alias, rel in tables
            if rel in catalog.tables and (q is None or q in (alias, rel)) and c in catalog.tables[rel].columns]
    if len(hits) != 1:
        return None, None
    return hits[0], hits[0].columns[c]


def _date_literal(node) -> dt.date | None:
    if isinstance(node, ast.TypeCast):
        tname = _names(node.typeName.names)[-1].lower()
        if tname not in ("date", "timestamptz", "timestamp"):
            return None
        node = node.arg
    if isinstance(node, ast.A_Const) and isinstance(node.val, ast.String):
        m = _DATE_RE.match(node.val.sval.strip())
        if m:
            return dt.date(int(m[1]), int(m[2]), int(m[3]))
    return None


def _has_zone(node) -> bool:
    if isinstance(node, ast.TypeCast):
        node = node.arg
    return (isinstance(node, ast.A_Const) and isinstance(node.val, ast.String)
            and bool(_HAS_ZONE_RE.search(node.val.sval.strip())) and not _DATE_RE.match(node.val.sval.strip()))


def _bound(node) -> tuple[dt.date | None, str | None]:
    """Evaluate a range bound. Returns (date, error)."""
    if _has_zone(node):
        return None, "range bounds must not carry an explicit time zone/offset (use the session time zone)"
    d = _date_literal(node)
    if d:
        return d, None
    if _op(node) == "+":
        base = _date_literal(node.lexpr)
        r = node.rexpr
        if base is None:
            return None, "upper bound must be a date literal or <date literal> + 1 day"
        if isinstance(r, ast.A_Const) and isinstance(r.val, ast.Integer) and r.val.ival == 1:
            return base + dt.timedelta(days=1), None
        if isinstance(r, ast.TypeCast) and _names(r.typeName.names)[-1].lower() == "interval":
            text = getattr(r.arg.val, "sval", "").strip().lower()
            if text in ("1 day", "1 days", "1day"):
                return base + dt.timedelta(days=1), None
            if text in ("24 hours", "24 hour", "24:00:00", "86400 seconds"):
                return None, ("upper bound uses 24 hours, not 1 day: on daylight-saving days a local "
                              "calendar day is 23 or 25 hours, so this is not equivalent to DATE(col) = d")
        return None, f"unsupported bound expression: {deparse(node)}"
    return None, f"unsupported bound expression: {deparse(node)}"


def _check_date_range(orig, new, catalog):
    errors: list[str] = []
    tables = _from_tables(orig.fromClause) or []
    target = None
    for c in _conjuncts(orig.whereClause):
        if _op(c) != "=":
            continue
        for side, other in ((c.lexpr, c.rexpr), (c.rexpr, c.lexpr)):
            col = None
            if isinstance(side, ast.FuncCall) and _func_name(side)[1] == "date" and len(side.args or ()) == 1:
                col = _col(side.args[0])
            elif isinstance(side, ast.TypeCast) and _names(side.typeName.names)[-1].lower() == "date":
                col = _col(side.arg)
            d = _date_literal(other)
            if col and d:
                target = (c, col, d)
    if not target:
        return ["date_range precondition: original WHERE has no top-level DATE(col) = <date literal>"], {}
    conj, col, d = target
    table, column = _type_of(catalog, tables, col)
    if column is None:
        return [f"date_range precondition: cannot resolve column {col[1]}"], {}
    if column.type not in ("timestamp with time zone", "timestamp without time zone", "date"):
        errors.append(f"date_range precondition: {col[1]} is {column.type}, not a date/timestamp")
    if column.type == "timestamp with time zone" and not catalog.db_timezone:
        errors.append("date_range precondition: the database time zone must be fixed for timestamptz columns")

    lower = upper = None
    rest_new = []
    for c in _conjuncts(new.whereClause):
        op, cc = _op(c), _col(getattr(c, "lexpr", None))
        if op in (">=", "<") and cc and cc[1] == col[1]:
            val, err = _bound(c.rexpr)
            if err:
                errors.append(err)
            elif op == ">=":
                lower = val
            else:
                upper = val
        else:
            rest_new.append(deparse(c))
        if isinstance(c, ast.A_Expr) and any(isinstance(n, ast.FuncCall) and _func_name(n)[1] == "date"
                                             and _col((n.args or [None])[0]) == col for n in walk(c)):
            errors.append("rewritten query still wraps the column in DATE()")
    if lower is None or upper is None:
        if not any("not equivalent" in e or "time zone" in e or "unsupported" in e for e in errors):
            errors.append(f"rewritten WHERE needs {col[1]} >= <date> AND {col[1]} < <date + 1 day>")
    else:
        if lower != d:
            errors.append(f"lower bound {lower} must equal the original date {d}")
        if upper != d + dt.timedelta(days=1):
            errors.append(f"upper bound {upper} must be the next calendar day ({d + dt.timedelta(days=1)})")
    rest_orig = [deparse(c) for c in _conjuncts(orig.whereClause) if c is not conj]
    if Counter(rest_orig) != Counter(rest_new):
        errors.append("the rewrite changed other WHERE conditions")
    errors += _same_outside(orig, new, _OUTER_SLOTS_EXCEPT_WHERE)
    return errors, {"column": col[1], "date": d.isoformat(), "column_type": column.type,
                    "session_time_zone": catalog.db_timezone}


def _is_not_null(catalog, tables, col, where) -> bool:
    _, column = _type_of(catalog, tables, col)
    if column is not None and column.not_null:
        return True
    for c in _conjuncts(where):
        if isinstance(c, ast.NullTest) and c.nulltesttype == _IS_NOT_NULL and _col(c.arg) and _col(c.arg)[1] == col[1]:
            return True
    return False


def _check_not_in(orig, new, catalog):
    errors: list[str] = []
    tables = _from_tables(orig.fromClause) or []
    target = None
    for c in _conjuncts(orig.whereClause):
        if isinstance(c, ast.BoolExpr) and c.boolop == _NOT and len(c.args) == 1:
            s = c.args[0]
            if isinstance(s, ast.SubLink) and s.subLinkType == _ANY_SUBLINK and not s.operName:
                target = (c, s)
    if not target:
        return ["not_in precondition: original WHERE has no top-level <col> NOT IN (SELECT ...)"], {}
    conj, sub = target
    outer_col = _col(sub.testexpr)
    sel = sub.subselect
    inner_tables = _from_tables(sel.fromClause) or []
    inner_col = _col(sel.targetList[0].val) if len(sel.targetList or ()) == 1 else None
    if not outer_col or not inner_col or len(inner_tables) != 1:
        return ["not_in precondition: only <column> NOT IN (SELECT <column> FROM <one table> ...) is supported"], {}
    if not _is_not_null(catalog, tables, outer_col, orig.whereClause):
        errors.append(f"not_in precondition failed: outer {outer_col[1]} is nullable; NOT IN and NOT EXISTS "
                      "differ when it is NULL")
    if not _is_not_null(catalog, inner_tables, inner_col, sel.whereClause):
        errors.append(f"not_in precondition failed: inner {inner_tables[0][1]}.{inner_col[1]} is nullable; "
                      "one NULL makes NOT IN return no rows while NOT EXISTS returns rows")
    found = False
    rest_new = []
    for c in _conjuncts(new.whereClause):
        if isinstance(c, ast.BoolExpr) and c.boolop == _NOT and isinstance(c.args[0], ast.SubLink):
            s = c.args[0]
            if s.subLinkType == _EXISTS_SUBLINK:
                ts = _from_tables(s.subselect.fromClause) or []
                eqs = [x for x in walk(s.subselect.whereClause) if _op(x) == "="]
                link = any({(_col(e.lexpr) or (None, ""))[1], (_col(e.rexpr) or (None, ""))[1]}
                           == {outer_col[1], inner_col[1]} or
                           ((_col(e.lexpr) or (None, ""))[1] == inner_col[1] == outer_col[1] == (_col(e.rexpr) or (None, ""))[1])
                           for e in eqs)
                if any(rel == inner_tables[0][1] for _, rel in ts) and link:
                    found = True
                    continue
            if s.subLinkType == _ANY_SUBLINK:
                errors.append("rewritten query still contains NOT IN")
        rest_new.append(deparse(c))
    if not found:
        errors.append(f"rewritten WHERE needs NOT EXISTS (SELECT 1 FROM {inner_tables[0][1]} WHERE "
                      f"{inner_col[1]} = {outer_col[1]} ...)")
    rest_orig = [deparse(c) for c in _conjuncts(orig.whereClause) if c is not conj]
    if Counter(rest_orig) != Counter(rest_new):
        errors.append("the rewrite changed other WHERE conditions")
    errors += _same_outside(orig, new, _OUTER_SLOTS_EXCEPT_WHERE)
    return errors, {"outer_column": outer_col[1], "inner": f"{inner_tables[0][1]}.{inner_col[1]}"}


def _check_scalar_subquery(orig, new, catalog):
    errors: list[str] = []
    outer_tables = _from_tables(orig.fromClause) or []
    target = None
    for i, rt in enumerate(orig.targetList or ()):
        if isinstance(rt.val, ast.SubLink) and rt.val.subLinkType == _EXPR_SUBLINK:
            target = (i, rt.val.subselect)
    if not target:
        return ["scalar_subquery precondition: no scalar subquery in the SELECT list"], {}
    idx, sel = target
    inner = _from_tables(sel.fromClause) or []
    if len(inner) != 1 or len(sel.targetList or ()) != 1 or sel.groupClause or sel.limitCount is not None:
        return ["scalar_subquery precondition: only a single-table, single-column lookup is supported"], {}
    i_alias, i_rel = inner[0]
    conj = _conjuncts(sel.whereClause)
    if len(conj) != 1 or _op(conj[0]) != "=":
        return ["scalar_subquery precondition: correlation must be exactly one equality"], {}
    l, r = _col(conj[0].lexpr), _col(conj[0].rexpr)
    if not l or not r:
        return ["scalar_subquery precondition: correlation must compare two columns"], {}
    inner_key, outer_ref = (l, r) if l[0] in (i_alias, i_rel) else (r, l)
    if inner_key[0] not in (i_alias, i_rel, None):
        return ["scalar_subquery precondition: cannot tell which side is the inner key"], {}
    table = catalog.tables.get(i_rel)
    if table is None or (inner_key[1],) not in table.unique_keys:
        errors.append(f"scalar_subquery precondition failed: {i_rel}.{inner_key[1]} is not a unique key, so a "
                      "LEFT JOIN could duplicate outer rows")
    join = next((f for f in new.fromClause or () if isinstance(f, ast.JoinExpr)), None)
    if join is None or join.jointype != _JOIN_LEFT or not isinstance(join.rarg, ast.RangeVar) \
            or join.rarg.relname.lower() != i_rel:
        errors.append(f"rewritten FROM needs ... LEFT JOIN {i_rel} ON {inner_key[1]} = {outer_ref[1]}")
    else:
        eqs = [x for x in walk(join.quals) if _op(x) == "="]
        cols = [{(_col(e.lexpr) or (None, ""))[1], (_col(e.rexpr) or (None, ""))[1]} for e in eqs]
        if len(eqs) != 1 or cols[0] != {inner_key[1], outer_ref[1]}:
            errors.append("the LEFT JOIN condition must be exactly the original correlation equality")
    if len(new.targetList or ()) != len(orig.targetList or ()):
        errors.append("the rewrite changed the number of output columns")
    if any(isinstance(n, ast.SubLink) and n.subLinkType == _EXPR_SUBLINK for n in walk(new.targetList)):
        errors.append("rewritten SELECT list still contains a scalar subquery")
    errors += _same_outside(orig, new, ("whereClause", "groupClause", "havingClause", "sortClause",
                                        "limitCount", "limitOffset", "distinctClause", "withClause"))
    return errors, {"inner": f"{i_rel}.{inner_key[1]}", "outer": outer_ref[1]}
