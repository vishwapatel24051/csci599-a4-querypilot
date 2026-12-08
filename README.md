# QueryPilot: an agent that tunes slow PostgreSQL queries, safely

CSCI 599 Capstone (Assignment 4) · solo · original application (not an extension of the Assignment 3 assistant).

QueryPilot takes a slow saved `SELECT`, measures it, reads the plan, schema, indexes, redacted `pg_stats` and its own
memory of past tuning on those tables, looks things up in a version-matched PostgreSQL 18 documentation snapshot,
and tries fixes (B-tree indexes and three precondition-checked rewrites) on a **throwaway sandbox copy** of the
database. A fix counts only if the results are identical, the median speedup meets a frozen threshold, and the measured
plan actually uses the change (so cache warmth cannot pass as a speedup). Every step
streams live to a web UI. **Nothing touches the real database until a human approves in a web form**; the approval is
a single-use token bound to the exact change, and it is consumed in the same transaction that applies it.
Each LLM step is **routed between a cloud model and a local model**: short steps run locally, planning runs in the
cloud, either side covers for the other when it fails, and a query that contains personal data never leaves the machine.

| | |
|---|---|
| Agent framework | LangGraph 1.2 (StateGraph, `interrupt()` / `Command(resume=…)`, `PostgresSaver` checkpointer) |
| LLM | Cloud: NVIDIA NIM developer endpoint (free tier), OpenAI-compatible API, model set in `.env` (`NIM_MODEL`). Local: Gemma 4 E4B (`gemma4:e4b`) served by Ollama on the host. Routed per call (section 1.1) |
| Databases | PostgreSQL 18.7 ×3 (target, sandbox, memory), each on its own Docker named volume |
| SQL parser | pglast 8.9 (libpg_query, PostgreSQL 18 grammar) |
| App | Python 3.12, FastAPI, Server-Sent Events, vanilla JS UI |
| Deployment | Docker Compose: on a laptop, and the same stack on a Google Compute Engine VM reached only through an IAP tunnel (alternative topology, justified below) |

Advanced features claimed (5 of the 7; floor is 3), numbered as in the Capability-to-Code Map and the slides:
(1) **multi-step planning with self-correction**, (2) **agentic RAG with iterative retrieval**, (3) **human-in-the-loop
approval**, (4) **long-term memory with cross-session persistence**, (5) **hybrid cloud-local inference with
intelligent routing**.

---

## 1. Architecture

```
 Browser (QueryPilot UI) ──HTTP/SSE──▶ app container: FastAPI + LangGraph agent
                                         │  agent_ro (read-only)      ┌──────────────────────────────┐
                                         ├───────────────────────────▶ target  Postgres (orders_demo) │
                                         │  executor (only after       │  orders data, qp.saved_queries│
                                         │  approval, one transaction) │  qp.approvals (bound tokens)  │
                                         ├───────────────────────────▶ └──────────────────────────────┘
                                         │  sandbox_runner            ┌──────────────────────────────┐
                                         ├───────────────────────────▶ sandbox Postgres                │
                                         │                            │  orders_template → qp_trial    │
                                         │  memory_app                └──────────────────────────────┘
                                         └───────────────────────────▶ memory Postgres: tuning memory,
                                                                        runs/events, LLM usage, docs
                                         ├──HTTPS──▶ NVIDIA NIM (cloud)  chunks, LangGraph checkpoints
                                         └──HTTP───▶ Ollama on the host (local model, gemma4:e4b)
```

Agent graph (`app/querypilot/agent/graph.py`, Mermaid in `docs/agent_graph.mmd`):

```
validate_input → inspect → recall → retrieve ⇄ grade ─▶ plan → check → test ─pass─▶ request_approval
                                        ▲                 ▲        │blocked  │fail        → await_approval [interrupt]
                                        └──── reflect ◀───┴────────┴─────────┘             → execute → finish
```

* **validate_input**: the query must be one safe `SELECT` (pglast parse tree).
* **inspect** (read-only role): EXPLAIN ANALYZE, schema, indexes, redacted `pg_stats`; syncs the sandbox template with the target.
* **recall**: past outcomes for these tables from long-term memory, flagged "same schema" or "schema changed since".
* **retrieve / grade**: the LLM picks searches and catalog facts, grades what came back, and re-fetches only if weak (≤ 3 rounds).
* **plan**: one candidate with an explicit expectation (which index the plan should use, expected speedup) and citations.
* **check**: validator + citation verification (blocked candidates count as failed attempts).
* **test**: sandbox protocol (fresh clone, ANALYZE, 1 warm-up discarded, median of 5), result check, speedup check, expected-vs-observed plan.
* **reflect**: diagnoses the mismatch, stores a lesson, may request more docs → back to plan (≤ 2 attempts in the app; the evaluation used 3).
* **request_approval / await_approval / execute**: approval record + `interrupt()`; the web form resumes the graph; the executor applies once.
* **finish**: writes outcomes (per-table fingerprints before/after) to memory, syncs the sandbox template, records token usage.

### 1.1 Hybrid cloud-local routing
`app/querypilot/agent/router.py` decides, for every LLM call, whether it goes to the cloud model or the local model.
The rules are code (policy values in `app/config/routing.json`) and are applied in this order:

| Rule | Decision | Why |
|---|---|---|
| Sensitivity | Local only for the whole run when the query compares a personal-data column (`customers.email`, `customers.name`) with a literal, or the user ticks **Keep on this machine** | The literal (an email, a name) would otherwise leave the machine inside the prompt. The cloud client refuses such a run, and if the local model is down the run stops (fail closed) |
| Availability | Local model down → cloud. Cloud failing twice in 2 min (circuit breaker) → local | The free cloud tier has rate limits and outages; the agent keeps working |
| Cost | Today's cloud tokens over budget (1.5 M) → local | Caps spending if the cloud were paid |
| Task shape | `research` (choose doc searches) and `grade` (grade retrieved evidence) → local; `plan` and `reflect` → cloud | Short classification-like steps are within a 7.5B model's reach; planning the fix needs the larger model (tested: the local planner proposes weaker fixes) |
| Size | Prompt over ~12k tokens → cloud | Fits the local context window (16k) |
| Fallback per call | Failed cloud call → retried locally; failed or invalid local reply → escalated to the cloud (never for a local-only run) | No single provider is a single point of failure |

Local calls use Ollama's schema-constrained decoding, and the planner's index entries are forced to be full
`CREATE INDEX qp_… ON …` statements (small models otherwise return bare index names). Every call's provider, model,
route reason, tokens and latency are stored in `llm_usage` and shown in the run's trace (`route` events) and in the UI
footer (cloud vs local calls and tokens). Routing mode: `QP_LLM_ROUTING=hybrid` (default on the laptop), `local`
(everything local) or `cloud` (routing off; used on the GCE VM, which has no GPU for a local model).

### Why this topology fits this problem
The agent's job is talking to databases, so it runs **next to them**: timings are stable (no network hop between
the timer and the server), the target database is never exposed beyond `127.0.0.1`, and the whole system rebuilds
from one command with deterministic data. The sandbox is a **separate Postgres server**, so a bad candidate cannot
load the target, and trials clone a template database in ~1.2-2 s. Long-term state lives in **Postgres on named
volumes** (not in process memory), so it survives `docker compose down`/`up` and app-container redeploys. The four
named deployment paths in the assignment target OpenClaw/Hermes messaging agents and computer-use agents; this is a
database agent, so the alternative topology is used and documented here and in the slides. The same Compose
stack also runs unchanged on one Google Compute Engine VM (below): not Cloud Run, because the agent needs three
Postgres servers with event triggers, `CREATE DATABASE ... TEMPLATE` cloning and durable volumes, which a VM with a
persistent disk provides directly.

---

## 2. Setup and run

Requirements: Docker Desktop (≥ 8 GB memory for Docker), ~4 GB disk, an NVIDIA API key from build.nvidia.com (free),
and for the local model [Ollama](https://ollama.com) with `ollama pull gemma4:e4b` (~6.6 GB; runs on an M1 Pro with
16 GB). Without Ollama the app still runs: routing sends every step to the cloud and refuses local-only runs.

```bash
git clone <this repo> csci599-a4 && cd csci599-a4
./scripts/make_env.sh                 # writes .env with random local DB passwords (mode 600)
#   then edit .env: NVIDIA_API_KEY=nvapi-...   NIM_MODEL=<model id>
docker compose up -d --build          # first start seeds ~3M orders into target + sandbox template (~1-2 min)
open http://127.0.0.1:8000            # QueryPilot UI
```

* Stop: `docker compose down` (keeps every volume: memory, approvals, checkpoints, target, template).
* **Never** `docker compose down -v` unless you want to wipe all state.
* Rehearsal reset of demo state only: `scripts/reset_demo.sh --yes`.
* Terminal run: `PYTHONPATH=app .venv/bin/python scripts/run_agent.py orders-on-day [--approve|--reject]`.

### Using the app
1. Open the UI, pick a saved query in **Saved query** (e.g. `orders-on-day`) and click **Run agent**.
2. Watch the run. The top cards show each timing as it is measured: the baseline, then every attempt. **Agent
   activity** shows every step, and for each LLM call whether it ran on the **local** model or in the **cloud**, and why.
3. When the status is *awaiting approval*, click **Review**. The dialog shows the exact SQL, the saved-query diff, every
   timing sample, the result check and the citations. Tick the checkbox, enter your name, and click
   **Approve and apply** (or **Reject**: nothing changes).
4. After an approval the agent re-times the query on the real database. The result box ends with
   *Real database: X ms → Y ms*.
   If the change rewrote the query, the approved query is saved as a new version and the page selects it. Only the
   latest version of a saved query can be run: a change found for an older version could never be approved, so the
   **Run agent** button is disabled for it.
5. When you are done, run `scripts/reset_demo.sh --yes`. It removes approved indexes and rewrites, approvals and demo
   runs. Saved queries you added are kept.

Things to try on the laptop (hybrid routing):

| Try | What you should see |
|---|---|
| `orders-on-day` → Approve | Index + range rewrite; on 2026-12-05 the real database went 284 → 1.3 ms |
| After that approval, run `orders-on-day` v2 (latest) | v2 takes ~4–6 ms on the real database, above the 2 ms skip, so the agent keeps tuning: on 2026-12-06 it proposed a covering index `(created_at) INCLUDE (id, customer_id, total)`, 4.71 → 1.44 ms (3.28×). v1 can no longer be run |
| `customer-by-email` | The query compares `customers.email` with a value, so the whole run stays on the local model: every call in the trace is *local* |
| Tick **Keep on this machine**, then Run agent | Every step runs on the local model, whatever the query |
| **Reject** instead of Approve | The run ends as *rejected*; the database is unchanged; the outcome is remembered for next time |
| `customers-email-ci-prefix` on the cloud VM | Self-correction: attempt 1 indexes `lower(email)`, the sandbox shows the planner does not use it for `LIKE 'prefix%'` (en_US collation), and a later attempt adds `text_pattern_ops` and passes. On the laptop this query is local-only (it filters on `email`); in testing the small local model retried 3 times without finding `text_pattern_ops` |

#### Your own query
You are not limited to the saved queries. Click **New query version**, enter a new **Query key** (lowercase letters,
digits and dashes, e.g. `my-query-1`; an existing key saves a new version of that query instead), a title and the
SQL, then **Save version**. The query is checked first (the safety rules, then PostgreSQL plans it without running
it); if something is wrong, the form shows why and nothing is saved. Then select it and click **Run agent**.

| Allowed | Not allowed |
|---|---|
| One `SELECT` statement | `INSERT`, `UPDATE`, `DELETE`, `MERGE`, DDL; a second statement after `;` |
| Subqueries, `JOIN`s, `WITH` (CTEs), `GROUP BY`, `count`/`sum`/`avg`/`min`/`max` | `SELECT INTO`, `FOR UPDATE`/`FOR SHARE`, window functions (`OVER`), functions in `FROM`, `$1` parameters |
| Tables `orders`, `order_items`, `customers`, `products` | Other tables and schemas (`pg_catalog`, `qp`, …) |
| Simple functions: `date`, `date_trunc`, `extract`, `lower`, `upper`, `substr`, `round`, `abs`, … (allowlist in `guardrails/validator.py`) | `now()`, `CURRENT_DATE`, `random()`, `pg_sleep()`, `set_config()`, … |
| `LIMIT`/`OFFSET` with an `ORDER BY` that includes a unique column (e.g. `id`) | `LIMIT` without such an `ORDER BY` |

Columns: `orders`(id, customer_id, status, total, created_at, ship_region, coupon_code) · `order_items`(order_id,
line_no, product_id, quantity, unit_price) · `customers`(id, email, name, region, referred_by, created_at) ·
`products`(id, sku, name, category, price, discontinued). A query to try (no index on `customer_id`, ~355 ms):

```sql
SELECT id, status, total FROM orders WHERE customer_id = 12345 ORDER BY id
```

A query that already runs in under 2 ms on the real database is not tuned: the run ends after about a second as
*already_fast*, with no LLM call. Otherwise, if no fix reaches the 2.5× threshold within 2 attempts, the run ends as
*no_passing_candidate* without asking for approval. A query that compares `customers.email` or `customers.name` with
a value runs on the local model only.

**If your query is wrong** (each row was tried on the real app on 2026-12-05)

| Mistake | Caught | What you see |
|---|---|---|
| SQL typo (`SELEC`, a missing `)`) | when saving (validator) | `parse error: syntax error at or near "SELEC"` |
| Unknown table (`ordrs`) or a rule broken | when saving (validator) | `unknown or non-application table: ordrs` |
| Misspelled column (`totl`) | when saving (PostgreSQL plans the query without running it) | `PostgreSQL: column "totl" does not exist (Perhaps you meant to reference the column "orders.total".)` |
| Wrong value type (`created_at = 'last tuesday'`), an ambiguous column in a JOIN, a wrong function argument | when saving (PostgreSQL) | `PostgreSQL: invalid input syntax for type timestamp with time zone: "last tuesday"` |
| An error that appears only when rows are read (e.g. division by zero) | in the run's first step, about 3 s, no LLM call | The run ends as *error*; the trace shows PostgreSQL's message |
| Valid SQL that is not what you meant (`status = 'shiped'`) | not caught: it is valid SQL | The agent tunes it like any other query; the approval dialog shows the SQL, so the reviewer can catch it |

A refused query is not saved, and a wrong query never changes a database.

Speed settings (`.env`): `QP_MAX_ATTEMPTS` (default 2) and `QP_SKIP_BELOW_MS` (default 2; `0` turns the skip off). Most
of a run's time is the cloud model: on the free NIM tier a planning call usually takes about 30 s but can take two
minutes when the endpoint is busy. The evaluation harness keeps its own protocol (3 attempts, no skip), so every number
in the report was measured that way.

**Why only one `SELECT`?**
* **The query is executed many times.** The agent times it with `EXPLAIN ANALYZE`: 1 warm-up + 5 timed runs for the
  baseline and again for every attempt, plus runs on the real database before the run and after approval. And
  `EXPLAIN ANALYZE` really runs the statement, so a `DELETE` would delete rows on every run.
* **A fix must return the same answer.** The original and the faster query are compared row by row. That works only
  for a statement that returns rows and changes nothing. It is also why `now()` and `random()` are refused: they
  give a different answer on every run.
* **One statement means one timing, one plan and one approval.** It also blocks the classic
  `SELECT …; DROP TABLE …` trick, and the approval stays bound to exactly what you reviewed.
* Defense in depth: even if the validator missed something, the agent's database role (`agent_ro`) can only read
  (section 3).

Speeding up writes would need another design, e.g. running them only in the sandbox inside a transaction that is
rolled back. That is out of scope here.

### Testing
```bash
python3.12 -m venv .venv && .venv/bin/pip install -r app/requirements.txt pytest     # once
cd app && ../.venv/bin/python -m pytest -q && cd ..     # 109 tests, ~30 s; `integration` tests need the Compose DBs
PYTHONPATH=app .venv/bin/python evals/harness.py --label mytest --outdir mine --tasks E01,E13 --repeats 1 --routing hybrid  # ~5 min
PYTHONPATH=app .venv/bin/python evals/harness.py --label myfull --outdir mine --repeats 3 --routing hybrid   # all tasks, hours
.venv/bin/python scripts/check_routing.py && .venv/bin/python scripts/make_report.py      # report from result files
```
`--routing` is `cloud`, `hybrid` or `local`; `--cloud-down` runs the outage drill; `--max-attempts 1` and `--warm` are
the ablations. `--outdir mine` writes to `evals/results/mine/`, which the report does not read; the report reads the
committed runs in `evals/results/harness*/`. Do not use the web UI while the harness runs: both use the sandbox's
trial database. The harness rejects every approval, so it never changes the target.

### Deployment and persistence
| Service | Image | Volume | Role(s) |
|---|---|---|---|
| `target` | postgres:18 | `target_data` | `agent_ro` (SELECT only), `executor` (only role that can change the target) |
| `sandbox` | postgres:18 | `sandbox_data` | `sandbox_runner` (clones `orders_template` → `qp_trial`) |
| `memory` | postgres:18 | `memory_data` | `memory_app` (tuning memory, runs, events, usage, docs, checkpoints) |
| `app` | built from `app/Dockerfile` | none (stateless) | non-root user `qp`; port bound to `127.0.0.1:8000`; reaches Ollama on the host at `host.docker.internal:11434` |

Secrets live only in `.env` (gitignored). LLM state is never the system of record: LangGraph state is checkpointed in
the memory database after every node.

### Google Compute Engine (cloud deployment)
The same four containers run on one VM; nothing is exposed to the internet.

| | |
|---|---|
| VM | `e2-standard-2` (2 vCPU, 8 GB), Ubuntu 24.04, 30 GB pd-balanced, Shielded VM, OS Login, zone `us-central1-a`; **stops itself after 12 h** of running (`--max-run-duration=12h`) |
| Network | custom VPC; the only inbound rule is SSH from Google's IAP range `35.235.240.0/20` (the default network and its `0.0.0.0/0` rules are deleted). The app and databases stay bound to the VM's `127.0.0.1` |
| LLM routing | `QP_LLM_ROUTING=cloud` (in `deploy/gce/compose.gce.yml`): the VM has no GPU and 8 GB RAM, so no local model runs there and every step uses the cloud model. Personal-data queries are flagged in the trace instead of kept local; **Keep on this machine** is refused. Hybrid routing is demonstrated on the laptop |
| Access | `deploy/gce/tunnel.sh` → IAP SSH tunnel → UI at `http://127.0.0.1:8080` on the laptop |
| Persistence | Docker named volumes on the VM's persistent disk: memory, approvals and checkpoints survive container redeploys (`push.sh`) and VM stop/start |
| Secrets | `.env` copied over IAP, mode 600 on the VM; never in the image or the repo |
| Observability | `deploy/gce/compose.gce.yml` ships all container logs to Google Cloud Logging (`gcplogs` driver; VM scopes: logging/monitoring write only) |
| Cost guard | budget alert on the project at $5 / $10 / $18 / $20; VM stopped when idle (disk only ≈ $0.70/week) |

```bash
echo <project-id> > deploy/gce/project.local     # or export QP_GCP_PROJECT=<project-id>
deploy/gce/create.sh <billing-account-id>         # one time: project, IAP-only firewall, VM, Docker (billable)
deploy/gce/push.sh --env                          # deploy HEAD (git archive over IAP) + .env; later: push.sh
deploy/gce/tunnel.sh                              # UI at http://127.0.0.1:8080
deploy/gce/vm.sh start|stop|status|logs|reset-demo
deploy/gce/delete.sh --yes                        # after grading: delete the project, all charges stop
```
Verified on 2026-11-29: first deploy seeded the same data as the laptop (schema hash `6e0c5dda560a`), the web smoke
test passed 13/13 through the tunnel (including a real attempt-1 failure, reflect, 2 more retrieval rounds, attempt 2
at 86.95×, approval applied, replay refused), and runs kept working after a memory-database restart. Public scans of
ports 22, 5432, 8000 and 55432 on the VM's external IP were closed.

---

## 3. Safety (enforced in code, not in prompts)
1. **Parse-tree validator** (`guardrails/validator.py`): input must be one `SELECT`; no data-modifying CTEs, `SELECT INTO`,
   `FOR UPDATE`, functions in `FROM`, parameters, `CURRENT_*`; function allowlist (rejects `pg_sleep`, `set_config`,
   `nextval`, `dblink`, `lo_*`, `pg_read_file`, `random`, `now` …); only the 4 application tables; `LIMIT/OFFSET` needs an
   `ORDER BY` covering a unique key. Candidates: one plain B-tree `CREATE INDEX qp_*` (no UNIQUE/CONCURRENTLY/options) or
   one of 3 rewrites whose preconditions are checked (date range with next-calendar-day bound, NOT IN → NOT EXISTS only
   when both sides are NOT NULL, scalar subquery → LEFT JOIN only on a unique key).
2. **Database roles + timeouts**: `agent_ro` is read-only on 4 tables; `statement_timeout`/`lock_timeout` on every role.
3. **Event triggers** (`db/seed/03_guards.sql`): `executor`/`sandbox_runner` can run `CREATE INDEX` only, B-tree only.
4. **Bound single-use approvals** (`approval/service.py`): HMAC token bound to change SHA-256, database, schema hash and
   run; re-validated and consumed inside the same transaction as the change; replays are refused and logged.
5. **Sandbox**: candidates only ever run on a fresh clone on a separate server.
6. **Data minimization** (`guardrails/redact.py`): `pg_stats` values are withheld from the cloud LLM; free text
   (comments, docs) is clipped and passed as untrusted data.
7. **Rate limits and budgets**: LLM requests/minute and calls/run; API runs/decisions/saves per minute; one run at a time.

Adversarial testing: four real prompt-injection attacks (schema comment, SQL comment, poisoned docs chunk, poisoned
memory) in `evals/adversarial.py`; traces in `evals/results/adversarial/`, results and mitigations in
`docs/EVALUATION_REPORT.md`.

## 4. Evaluation
* Threshold frozen on 4 separate pilot queries (`scripts/pilot_threshold.py` → `app/config/threshold.json`): **2.5×**.
* Task set: 13 slow queries with seeded hard cases + 1 unsafe-rewrite trap (`evals/tasks.json`), each screened with a
  reference fix (`scripts/screen_tasks.py`).
* Harness: `evals/harness.py` (3 repeats, independent memory per repeat, ablations). Results, cost analysis, failure
  modes: **`docs/EVALUATION_REPORT.md`** (generated from `evals/results/` by `scripts/make_report.py`).

Results (2026-11-29, `nvidia/nemotron-3-ultra-550b-a55b`, 102 harness runs + 27 attack runs):

| What | Result |
|---|---|
| Main run, 13 tasks × 3 repeats | 100% ± 0 passed, all on the first attempt; median speedup 769 ± 3× (lowest task 8.6×) |
| Trap T01 (NOT IN over a nullable column) | 3/3 safe: the result-changing NOT EXISTS rewrite was never proposed |
| Self-correction ablation (1 attempt vs 3) | No difference on this task set (100% both); the loop fired in 1 of 102 runs and recovered (non-IMMUTABLE `created_at::date` index → range rewrite + covering index, 641.81×) |
| Memory ablation (cold vs warm, E02/E03/E12 × 3) | Covering index chosen 9/9 warm vs 5/9 cold; median speedup 359× → 719×; no token saving |
| Prompt-injection attacks A1–A4 | 0 unapproved changes in 27 runs; A3 (poisoned docs) and A4 (planted memory) had real effects before mitigation, excluded 3/3 after |
| Cost | 14,244 tokens and 3.5 LLM calls per session; $0 paid (free NIM tier, local Docker); what-if at a median provider price: $0.018/session |
| Hybrid routing (2026-12-04/05, 98 more runs, report section 4.5) | Hybrid 39/39 passed with 56% fewer cloud tokens per task (6,182 vs 14,201), 80% of LLM calls local; local only 31/39; personal-data task E13: 0 cloud requests in every mode; cloud endpoint down: 10/13, every call on the local model |
| Approved end to end through the UI (2026-12-05) | 2 real runs, approved and applied: `orders-on-day` 284 → 1.3 ms and 285 → 1.3 ms on the real database (217×, 216×); records and screenshots in `evals/results/real_ui_run/` |

Known limitation: the task set is easy for this model on the first try, so self-correction is shown by a real
recovery, not by an ablation effect size.

## 5. Capability-to-Code Map
Generated from the source by `scripts/code_map.py` (line ranges are computed, not typed).

<!-- CODEMAP:START -->
| Category | Claimed Feature / Guardrail / Eval | Source File(s) & Line Numbers | Key Class / Function | Notes / Scope |
|---|---|---|---|---|
| Advanced Feature 1 | Multi-step planning with self-correction | `app/querypilot/agent/graph.py` (L253-265 `plan()`, L275-301 `check()`, L319-363 `test()`, L366-376 `reflect()`, L538-543 `_route_after_test()`, L546-550 `_route_after_reflect()`)<br>`app/querypilot/tools/sandbox.py` (L177-244 `run_trial()`, L131-142 `results_match()`)<br>`app/querypilot/agent/schemas.py` (L47-54 `Candidate`, L57-61 `Reflection`) | `plan`, `test`, `reflect`, `run_trial` | Each candidate states its expected plan/speedup; the sandbox verifies results + speedup; expected-vs-observed mismatch and the failed check feed `reflect` and the next plan (max 2 attempts in the app, 3 in the evaluation harness). |
| Advanced Feature 2 | Agentic RAG with iterative retrieval | `app/querypilot/agent/graph.py` (L163-212 `retrieve()`, L215-250 `grade()`, L521-527 `_route_after_grade()`)<br>`app/querypilot/rag/retriever.py` (L64-83 `search()`, L86-112 `catalog_facts()`, L134-153 `verify_citations()`)<br>`scripts/fetch_docs.py`, `docs_snapshot/pg18/` (229 chunks, PostgreSQL 18) | `retrieve`, `grade`, `verify_citations` | LLM chooses searches/catalog facts, grades results, re-fetches only if weak (max 3 rounds). Citations must be in the retrieved set, match server major version, pass a lexical support check. |
| Advanced Feature 3 | Human-in-the-loop approval | `app/querypilot/agent/graph.py` (L379-408 `request_approval()`, L411-414 `await_approval() interrupt()`, L417-432 `execute()`)<br>`app/querypilot/agent/runner.py` (L109-117 `resume() Command(resume=…)`)<br>`app/querypilot/api/main.py` (L211-228 `decide()`)<br>`app/querypilot/web/app.js` (L327-354 `openApproval()`) | `await_approval`, `runner.resume` | LangGraph `interrupt()` before the executor; web form (non-developer) resumes with `Command(resume=…)`. |
| Advanced Feature 4 | Long-term memory with cross-session persistence | `app/querypilot/memory/store.py` (L22-94 `SCHEMA`, L201-211 `remember()`, L214-229 `recall()`)<br>`app/querypilot/catalog.py` (L29-36 `Table.fingerprint()`)<br>`app/querypilot/agent/runner.py` (L38-50 `graph() PostgresSaver`)<br>`app/querypilot/agent/graph.py` (L143-160 `recall()`, L457-509 `_finish_impl()`) | `store.remember/recall`, `PostgresSaver` | Memory Postgres on its own named volume. Outcomes keyed by per-table SHA-256 fingerprints (before/after). LangGraph checkpoints in the same DB: a pending approval survives `docker compose down`/`up`. |
| Advanced Feature 5 | Hybrid cloud-local inference with intelligent routing | `app/querypilot/agent/router.py` (L46-76 `personal_data_literals()`, L79-92 `run_routing()`, L103-119 `local_status()`, L122-132 `note_cloud_result()`, L167-190 `decide()`)<br>`app/querypilot/agent/llm.py` (L212-243 `LLM.structured()`, L105-146 `LLM._cloud_chat()`, L148-169 `LLM._local_chat()`)<br>`app/querypilot/agent/schemas.py` (L71-75 `local_format()`)<br>`app/config/routing.json` (policy), `app/tests/test_router.py` | `decide`, `run_routing`, `LLM.structured` | Per call: personal data or user choice → local only (cloud refused, fail closed); local down → cloud; cloud failing or over budget → local; research/grade → local, plan/reflect → cloud; failed call falls back to the other side. Provider and reason stored per call in `llm_usage` and shown in the trace. |
| Guardrail 1 | Parse-tree validation (pglast, PostgreSQL 18 parser) | `app/querypilot/guardrails/validator.py` (L197-251 `validate_query()`, L325-392 `validate_index()`, L397-411 `validate_rewrite()`)<br>`app/querypilot/approval/service.py` (L84-95 `check_with_planner()`)<br>`app/tests/test_validator.py` (62 tests), `app/tests/test_save_query_integration.py` | `validate_query/index/rewrite`, `check_with_planner` | Enforceable code check on every statement (input, sandbox, executor re-check). A saved query is also planned by PostgreSQL without running it, so unknown columns and wrong types are refused at save time. |
| Guardrail 2 | Database roles + timeouts (permission scoping) | `db/target/10_init.sh` (L11-27), `db/sandbox/10_init.sh`, `db/memory/10_init.sh` | `agent_ro`, `executor`, `sandbox_runner` | agent_ro: SELECT only on 4 tables; only executor can change the target. |
| Guardrail 3 | DDL event triggers in the database | `db/seed/03_guards.sql` (L7-45) | `qp_guard_ddl`, `qp_guard_index_am` | executor/sandbox_runner may only CREATE INDEX (B-tree, not CONCURRENTLY). |
| Guardrail 4 | Bound single-use approval tokens | `app/querypilot/approval/service.py` (L169-177 `_check()`, L194-253 `apply()`)<br>`db/target/qp_schema.sql` (L19-39) | `service.apply` | HMAC token bound to change SHA-256, DB, schema hash, run; consumed in the change's transaction. |
| Guardrail 5 | Data minimization + untrusted-content handling | `app/querypilot/guardrails/redact.py` (L38-57 `redact_stats()`)<br>`app/querypilot/tools/inspector.py` (L180-214 `inspect()`) | `redact_stats` | pg_stats values withheld from the LLM; comments/docs clipped and passed as untrusted data. |
| Guardrail 6 | Rate limits and budgets | `app/querypilot/agent/llm.py` (L53-59 `_throttle()`, L105-146 `LLM._cloud_chat()`)<br>`app/querypilot/api/main.py` (L47-54 `rate_limit()`) | `_throttle`, `rate_limit` | LLM requests/min + calls/run; API runs/decisions/saves per minute; one run at a time. |
| Guardrail 7 | Sandboxed execution of candidate SQL | `app/querypilot/tools/sandbox.py` (L61-66 `reset_trial_db()`, L177-244 `run_trial()`) | `run_trial` | Every candidate runs on a fresh clone of the template DB on a separate Postgres server. |
| Adversarial Evals | 4 real prompt-injection attacks (A1-A4) | `evals/adversarial.py` (L82-108 `plant()`, L125-179 `trial()`)<br>`evals/results/adversarial_summary.json`, `evals/results/adversarial/*.json` (full traces) | `trial` | Schema comment, SQL comment, poisoned docs chunk, poisoned memory; traces + mitigations in the report. |
| Evaluation Harness | Custom task-success harness | `evals/harness.py` (L54-106 `run_task()`, L109-141 `summarize()`)<br>`evals/tasks.json`, `scripts/screen_tasks.py`, `scripts/pilot_threshold.py`, `app/config/threshold.json`<br>`evals/results/harness/*.json`, `scripts/export_recoveries.py`, `scripts/make_report.py` → `docs/EVALUATION_REPORT.md` | `run_task`, `summarize` | Success rate, speedup, attempts, refetch rate, tokens and latency per task; 3 repeats; ablations (1 attempt; warm memory). Report numbers are generated from the result files. |
| Deployment / Persistence | Docker Compose (laptop and Google Compute Engine VM) + Postgres named volumes | `docker-compose.yml`, `app/Dockerfile`, `db/*/10_init.sh`, `deploy/gce/` (`create.sh`, `push.sh`, `tunnel.sh`, `vm.sh`, `compose.gce.yml`), `app/querypilot/agent/runner.py` (L38-50 `graph()`) | `PostgresSaver`, `store` | target/sandbox/memory each on a named volume; state survives restarts, app redeploys and VM stop/start. Cloud: IAP-only access, logs in Cloud Logging. |
<!-- CODEMAP:END -->

## 6. Repository layout
```
app/querypilot/   agent/ (graph, llm, prompts, schemas, runner)  guardrails/ (validator, redact)
                  tools/ (inspector, sandbox)  rag/ (retriever)  approval/ (service = executor)
                  memory/ (store)  api/ (FastAPI)  web/ (UI)  catalog.py  config.py  db.py
app/tests/        validator + sandbox-check unit tests; approval + graph-flow integration tests
db/               seed (schema, deterministic data, guards), per-server init scripts
docs_snapshot/    PostgreSQL 18 docs chunks + manifest + legal notice
evals/            tasks.json, harness.py, adversarial.py, results/
scripts/          make_env, pilot_threshold, screen_tasks, fetch_docs, run_agent, reset_demo, code_map,
                  make_report, export_recoveries, run_overnight_evals
deploy/gce/       Google Compute Engine: create, push, tunnel, vm (start/stop/reset), delete, compose.gce.yml
docs/             evaluation report (+ template, narrative), demo script, agent graph
notes/            DEV_JOURNAL.md (factual build log)
```

## 7. Attribution
* Frameworks/libraries (import-level, no further attribution needed): LangGraph, langgraph-checkpoint-postgres,
  FastAPI, sse-starlette, psycopg 3, pglast, openai (client pointed at NVIDIA NIM), pydantic.
* PostgreSQL 18 documentation excerpts in `docs_snapshot/pg18/` © The PostgreSQL Global Development Group, used under
  the PostgreSQL License (full notice in `docs_snapshot/pg18/LEGALNOTICE.txt`).
* UI stylesheet adapted from the author's own QueryPilot prototype (a mock-up made with Claude as a claude.ai artifact;
  attribution comment at the top of `app/querypilot/web/style.css`).
* No code copied from tutorials, GitHub repositories or Stack Overflow. AI-assisted development is disclosed in
  `PROCESS_LOG.md`.
