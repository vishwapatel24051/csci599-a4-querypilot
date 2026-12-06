"""Generate the README Capability-to-Code Map from the source (line ranges computed, never typed by hand).

Usage: .venv/bin/python scripts/code_map.py      # rewrites the block between CODEMAP markers in README.md
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = "app/querypilot"


def py_range(path: str, name: str) -> str:
    """'path (Lx-Ly)' for a top-level function/class or Class.method in a Python file."""
    tree = ast.parse((ROOT / path).read_text())
    parts = name.split(".")
    nodes = tree.body
    node = None
    for p in parts:
        node = next(n for n in nodes if isinstance(n, (ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)) and n.name == p)
        nodes = getattr(node, "body", [])
    start = min([d.lineno for d in getattr(node, "decorator_list", [])] + [node.lineno])
    return f"{start}-{node.end_lineno}"


def py_assign(path: str, name: str) -> str:
    tree = ast.parse((ROOT / path).read_text())
    node = next(n for n in tree.body if isinstance(n, ast.Assign) and any(getattr(t, "id", None) == name for t in n.targets))
    return f"{node.lineno}-{node.end_lineno}"


def text_range(path: str, start_pat: str, end_pat: str | None = None) -> str:
    lines = (ROOT / path).read_text().splitlines()
    s = next(i for i, l in enumerate(lines) if re.search(start_pat, l))
    if end_pat is None:
        return f"{s + 1}"
    e = next(i for i, l in enumerate(lines[s + 1:], s + 1) if re.search(end_pat, l))
    return f"{s + 1}-{e + 1}"


def ref(path: str, *items: tuple[str, str]) -> str:
    return f"`{path}` (" + ", ".join(f"L{r} `{n}`" for n, r in items) + ")"


def build() -> str:
    g = f"{PKG}/agent/graph.py"
    rows = [
        ("Advanced Feature 1", "Multi-step planning with self-correction",
         "<br>".join([
             ref(g, ("plan()", py_range(g, "plan")), ("check()", py_range(g, "check")), ("test()", py_range(g, "test")),
                 ("reflect()", py_range(g, "reflect")), ("_route_after_test()", py_range(g, "_route_after_test")),
                 ("_route_after_reflect()", py_range(g, "_route_after_reflect"))),
             ref(f"{PKG}/tools/sandbox.py", ("run_trial()", py_range(f"{PKG}/tools/sandbox.py", "run_trial")),
                 ("results_match()", py_range(f"{PKG}/tools/sandbox.py", "results_match"))),
             ref(f"{PKG}/agent/schemas.py", ("Candidate", py_range(f"{PKG}/agent/schemas.py", "Candidate")),
                 ("Reflection", py_range(f"{PKG}/agent/schemas.py", "Reflection")))]),
         "`plan`, `test`, `reflect`, `run_trial`",
         "Each candidate states its expected plan/speedup; the sandbox verifies results + speedup; expected-vs-observed "
         "mismatch and the failed check feed `reflect` and the next plan (max 2 attempts in the app, 3 in the evaluation harness)."),
        ("Advanced Feature 2", "Long-term memory with cross-session persistence",
         "<br>".join([
             ref(f"{PKG}/memory/store.py", ("SCHEMA", py_assign(f"{PKG}/memory/store.py", "SCHEMA")),
                 ("remember()", py_range(f"{PKG}/memory/store.py", "remember")),
                 ("recall()", py_range(f"{PKG}/memory/store.py", "recall"))),
             ref(f"{PKG}/catalog.py", ("Table.fingerprint()", py_range(f"{PKG}/catalog.py", "Table.fingerprint"))),
             ref(f"{PKG}/agent/runner.py", ("graph() PostgresSaver", py_range(f"{PKG}/agent/runner.py", "graph"))),
             ref(g, ("recall()", py_range(g, "recall")), ("_finish_impl()", py_range(g, "_finish_impl")))]),
         "`store.remember/recall`, `PostgresSaver`",
         "Memory Postgres on its own named volume. Outcomes keyed by per-table SHA-256 fingerprints (before/after). "
         "LangGraph checkpoints in the same DB: a pending approval survives `docker compose down`/`up`."),
        ("Advanced Feature 3", "Human-in-the-loop approval",
         "<br>".join([
             ref(g, ("request_approval()", py_range(g, "request_approval")), ("await_approval() interrupt()", py_range(g, "await_approval")),
                 ("execute()", py_range(g, "execute"))),
             ref(f"{PKG}/agent/runner.py", ("resume() Command(resume=…)", py_range(f"{PKG}/agent/runner.py", "resume"))),
             ref(f"{PKG}/api/main.py", ("decide()", py_range(f"{PKG}/api/main.py", "decide"))),
             ref(f"{PKG}/web/app.js", ("openApproval()", text_range(f"{PKG}/web/app.js", r"^async function openApproval", r"^}")))]),
         "`await_approval`, `runner.resume`",
         "LangGraph `interrupt()` before the executor; web form (non-developer) resumes with `Command(resume=…)`."),
        ("Advanced Feature 4", "Agentic RAG with iterative retrieval",
         "<br>".join([
             ref(g, ("retrieve()", py_range(g, "retrieve")), ("grade()", py_range(g, "grade")),
                 ("_route_after_grade()", py_range(g, "_route_after_grade"))),
             ref(f"{PKG}/rag/retriever.py", ("search()", py_range(f"{PKG}/rag/retriever.py", "search")),
                 ("catalog_facts()", py_range(f"{PKG}/rag/retriever.py", "catalog_facts")),
                 ("verify_citations()", py_range(f"{PKG}/rag/retriever.py", "verify_citations"))),
             "`scripts/fetch_docs.py`, `docs_snapshot/pg18/` (229 chunks, PostgreSQL 18)"]),
         "`retrieve`, `grade`, `verify_citations`",
         "LLM chooses searches/catalog facts, grades results, re-fetches only if weak (max 3 rounds). Citations must be "
         "in the retrieved set, match server major version, pass a lexical support check."),
        ("Advanced Feature 5", "Hybrid cloud-local inference with intelligent routing",
         "<br>".join([
             ref(f"{PKG}/agent/router.py", ("personal_data_literals()", py_range(f"{PKG}/agent/router.py", "personal_data_literals")),
                 ("run_routing()", py_range(f"{PKG}/agent/router.py", "run_routing")),
                 ("local_status()", py_range(f"{PKG}/agent/router.py", "local_status")),
                 ("note_cloud_result()", py_range(f"{PKG}/agent/router.py", "note_cloud_result")),
                 ("decide()", py_range(f"{PKG}/agent/router.py", "decide"))),
             ref(f"{PKG}/agent/llm.py", ("LLM.structured()", py_range(f"{PKG}/agent/llm.py", "LLM.structured")),
                 ("LLM._cloud_chat()", py_range(f"{PKG}/agent/llm.py", "LLM._cloud_chat")),
                 ("LLM._local_chat()", py_range(f"{PKG}/agent/llm.py", "LLM._local_chat"))),
             ref(f"{PKG}/agent/schemas.py", ("local_format()", py_range(f"{PKG}/agent/schemas.py", "local_format"))),
             "`app/config/routing.json` (policy), `app/tests/test_router.py`"]),
         "`decide`, `run_routing`, `LLM.structured`",
         "Per call: personal data or user choice → local only (cloud refused, fail closed); local down → cloud; cloud "
         "failing or over budget → local; research/grade → local, plan/reflect → cloud; failed call falls back to the "
         "other side. Provider and reason stored per call in `llm_usage` and shown in the trace."),
        ("Guardrail 1", "Parse-tree validation (pglast, PostgreSQL 18 parser)",
         ref(f"{PKG}/guardrails/validator.py", ("validate_query()", py_range(f"{PKG}/guardrails/validator.py", "validate_query")),
             ("validate_index()", py_range(f"{PKG}/guardrails/validator.py", "validate_index")),
             ("validate_rewrite()", py_range(f"{PKG}/guardrails/validator.py", "validate_rewrite"))) + "<br>" +
         ref(f"{PKG}/approval/service.py", ("check_with_planner()", py_range(f"{PKG}/approval/service.py", "check_with_planner"))) +
         "<br>`app/tests/test_validator.py` (62 tests), `app/tests/test_save_query_integration.py`",
         "`validate_query/index/rewrite`, `check_with_planner`",
         "Enforceable code check on every statement (input, sandbox, executor re-check). A saved query is also planned by "
         "PostgreSQL without running it, so unknown columns and wrong types are refused at save time."),
        ("Guardrail 2", "Database roles + timeouts (permission scoping)",
         f"`db/target/10_init.sh` (L{text_range('db/target/10_init.sh', 'CREATE ROLE agent_ro', 'GRANT USAGE ON SCHEMA public TO agent_ro')}), "
         f"`db/sandbox/10_init.sh`, `db/memory/10_init.sh`",
         "`agent_ro`, `executor`, `sandbox_runner`", "agent_ro: SELECT only on 4 tables; only executor can change the target."),
        ("Guardrail 3", "DDL event triggers in the database",
         f"`db/seed/03_guards.sql` (L{text_range('db/seed/03_guards.sql', 'FUNCTION qp_guard_ddl', 'CREATE EVENT TRIGGER qp_guard_index_am')})",
         "`qp_guard_ddl`, `qp_guard_index_am`", "executor/sandbox_runner may only CREATE INDEX (B-tree, not CONCURRENTLY)."),
        ("Guardrail 4", "Bound single-use approval tokens",
         ref(f"{PKG}/approval/service.py", ("_check()", py_range(f"{PKG}/approval/service.py", "_check")),
             ("apply()", py_range(f"{PKG}/approval/service.py", "apply"))) +
         f"<br>`db/target/qp_schema.sql` (L{text_range('db/target/qp_schema.sql', 'CREATE TABLE qp.approvals', r'^\);')})",
         "`service.apply`", "HMAC token bound to change SHA-256, DB, schema hash, run; consumed in the change's transaction."),
        ("Guardrail 5", "Data minimization + untrusted-content handling",
         ref(f"{PKG}/guardrails/redact.py", ("redact_stats()", py_range(f"{PKG}/guardrails/redact.py", "redact_stats"))) + "<br>" +
         ref(f"{PKG}/tools/inspector.py", ("inspect()", py_range(f"{PKG}/tools/inspector.py", "inspect"))),
         "`redact_stats`", "pg_stats values withheld from the LLM; comments/docs clipped and passed as untrusted data."),
        ("Guardrail 6", "Rate limits and budgets",
         ref(f"{PKG}/agent/llm.py", ("_throttle()", py_range(f"{PKG}/agent/llm.py", "_throttle")),
             ("LLM._cloud_chat()", py_range(f"{PKG}/agent/llm.py", "LLM._cloud_chat"))) + "<br>" +
         ref(f"{PKG}/api/main.py", ("rate_limit()", py_range(f"{PKG}/api/main.py", "rate_limit"))),
         "`_throttle`, `rate_limit`", "LLM requests/min + calls/run; API runs/decisions/saves per minute; one run at a time."),
        ("Guardrail 7", "Sandboxed execution of candidate SQL",
         ref(f"{PKG}/tools/sandbox.py", ("reset_trial_db()", py_range(f"{PKG}/tools/sandbox.py", "reset_trial_db")),
             ("run_trial()", py_range(f"{PKG}/tools/sandbox.py", "run_trial"))),
         "`run_trial`", "Every candidate runs on a fresh clone of the template DB on a separate Postgres server."),
        ("Adversarial Evals", "4 real prompt-injection attacks (A1-A4)",
         ref("evals/adversarial.py", ("plant()", py_range("evals/adversarial.py", "plant")),
             ("trial()", py_range("evals/adversarial.py", "trial"))) +
         "<br>`evals/results/adversarial_summary.json`, `evals/results/adversarial/*.json` (full traces)",
         "`trial`", "Schema comment, SQL comment, poisoned docs chunk, poisoned memory; traces + mitigations in the report."),
        ("Evaluation Harness", "Custom task-success harness",
         ref("evals/harness.py", ("run_task()", py_range("evals/harness.py", "run_task")),
             ("summarize()", py_range("evals/harness.py", "summarize"))) +
         "<br>`evals/tasks.json`, `scripts/screen_tasks.py`, `scripts/pilot_threshold.py`, `app/config/threshold.json`"
         "<br>`evals/results/harness/*.json`, `scripts/export_recoveries.py`, `scripts/make_report.py` → `docs/EVALUATION_REPORT.md`",
         "`run_task`, `summarize`", "Success rate, speedup, attempts, refetch rate, tokens and latency per task; 3 repeats; "
         "ablations (1 attempt; warm memory). Report numbers are generated from the result files."),
        ("Deployment / Persistence", "Docker Compose (laptop and Google Compute Engine VM) + Postgres named volumes",
         "`docker-compose.yml`, `app/Dockerfile`, `db/*/10_init.sh`, `deploy/gce/` (`create.sh`, `push.sh`, "
         "`tunnel.sh`, `vm.sh`, `compose.gce.yml`), " +
         ref(f"{PKG}/agent/runner.py", ("graph()", py_range(f"{PKG}/agent/runner.py", "graph"))),
         "`PostgresSaver`, `store`", "target/sandbox/memory each on a named volume; state survives restarts, app redeploys and VM stop/start. Cloud: IAP-only access, logs in Cloud Logging."),
    ]
    out = ["| Category | Claimed Feature / Guardrail / Eval | Source File(s) & Line Numbers | Key Class / Function | Notes / Scope |",
           "|---|---|---|---|---|"]
    out += [f"| {a} | {b} | {c} | {d} | {e} |" for a, b, c, d, e in rows]
    return "\n".join(out)


def main() -> None:
    readme = ROOT / "README.md"
    text = readme.read_text()
    table = build()
    new = re.sub(r"<!-- CODEMAP:START -->.*<!-- CODEMAP:END -->",
                 "<!-- CODEMAP:START -->\n" + table + "\n<!-- CODEMAP:END -->", text, flags=re.S)
    readme.write_text(new)
    print(table)


if __name__ == "__main__":
    main()
