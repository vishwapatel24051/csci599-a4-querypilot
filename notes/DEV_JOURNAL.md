# Development journal (factual log; source material for PROCESS_LOG.md, which the author writes)

## 2026-11-28 — Phase 0: databases
- Stack fixed: PostgreSQL 18.7 (postgres:18 image), pglast 8.9 (parser = PostgreSQL 18.6 grammar), Python 3.12,
  LangGraph 1.2.24, langgraph-checkpoint-postgres 3.2.1, psycopg 3.3.9, FastAPI 0.165, openai SDK 3.60 (pointed at NVIDIA NIM).
- Plan PG16 -> PG18 so validator parser, server and docs snapshot are the same major version.
- Seed: 200k customers, 10k products, 3,000,365 orders, 6,000,731 order_items; 909 MB; 35 s to seed.
  Hard cases: 2% NULL customer_id, ~1% duplicate emails, 35% NULL referred_by, 25 orders of customer 4821 sharing one
  created_at, 40 orders at midnight/DST boundaries around 2026-03-08 (US DST start).
- Timings with parallel workers on (10 CPUs): Query A 122 ms, Query B 132-155 ms. Set max_parallel_workers_per_gather=0:
  Query A ~150 ms, Query B ~370 ms (serial).
- Guardrail checks (manual, psql):
  - agent_ro: CREATE INDEX -> "read-only transaction"; after SET default_transaction_read_only=off -> "must be owner";
    pg_sleep -> permission denied; qp.approvals -> permission denied for schema; temp table -> denied.
  - executor: DROP INDEX / ALTER TABLE / CREATE TABLE -> blocked by qp_guard_ddl event trigger;
    SET session_replication_role -> denied; hash index and CONCURRENTLY -> blocked pre-build; btree in txn -> allowed.
- Bugs found while testing: (1) CREATE INDEX needs CREATE on the schema, so executor keeps it (event trigger blocks other
  DDL). (2) Guard reading the role name from a custom GUC was bypassable (session can SET it) -> hard-coded names.
  (3) Non-btree check only at ddl_command_end let a hash index build for >2 min before failing -> added pre-build check.
- Sandbox clone from template: FILE_COPY 1.2-2.0 s, WAL_LOG 3.6 s -> use FILE_COPY.

## 2026-11-28 — Phase 1: tools without AI
- Validator (pglast 8.9): 53 unit tests pass (pg_sleep, set_config, nextval, dblink, lo_import, pg_read_file, random/now,
  data-modifying CTEs, SELECT INTO, FOR UPDATE, multi-statement, DROP/SET/DELETE, qp.* and catalog tables, LIMIT without
  unique tie-breaker, hash/CONCURRENTLY/UNIQUE indexes, three rewrite patterns with preconditions).
- Threshold pilot (scripts/pilot_threshold.py, 4 pilot queries NOT in the eval set): noise ratio <= 1.164 (3 baselines each),
  unhelpful indexes <= 1.01x, helpful indexes 2.55x .. 4190x -> threshold frozen at 2.5x (app/config/threshold.json).
- Milestone (sandbox, median of 5 after 1 warm-up, fresh clone per trial):
  - Query A + (customer_id, status, created_at DESC, id DESC): 127.99 ms -> 0.07 ms = 1828x, 50 rows identical in order. PASS.
  - Query B + index on created_at only: 0.98x -> FAIL speedup (DATE() wrapper blocks the index).
  - Query B + index on date(created_at): PostgreSQL error "functions in index expression must be marked IMMUTABLE" -> FAIL.
  - Query B rewrite (half-open range) + index: 378.71 ms -> 3.53 ms = 107x, 4359 rows identical in order. PASS.
  - Validator rejects the "+ INTERVAL '24 hours'" upper bound (DST day is 23 h) and bounds with explicit UTC offsets.

## 2026-11-28 (late) — Phase 2/3/4 core without the LLM key
- Memory store (runs, run_events, llm_usage, tuning_outcomes, docs_chunks) in the memory DB; LangGraph PostgresSaver
  tables in the same DB (setup() ran).
- Docs snapshot: 29 PostgreSQL 18 manual pages -> 229 section chunks with anchors; PostgreSQL legal notice saved.
- Executor integration tests pass: forged token refused, first apply applies, replay refused ("already used"),
  schema change after testing -> refused (schema hash mismatch). Attempts logged in qp.approval_attempts.
- Graph (11 nodes + finish) compiled with the Postgres checkpointer; Mermaid exported to docs/agent_graph.mmd.
- Stub-LLM flow test on Query B passes: attempt 1 (index only) FAILED speedup in the real sandbox and the expectation
  check reported index_used=False; reflect -> attempt 2 (range rewrite + index) PASSED; interrupt(); resumed with
  Command(resume=reject); executor recorded rejection; lesson stored in tuning_outcomes; replay refused.
- Waiting for NVIDIA_API_KEY to pick the model and run the real agent.

## 2026-11-28 (20:25) — Phase 5 + evaluation tooling
- FastAPI + SSE API and live web UI (prototype layout, real data); app container builds and runs healthy under Compose.
- Evaluation task set evals/tasks.json: 13 tasks + 1 trap; screened with reference fixes in the sandbox (all pass,
  4.7x-4621x; baselines 9-461 ms). Two literals fixed after screening found 0-row results (C777 -> C877, shared42 -> shared310).
- evals/harness.py (repeats, per-repeat memory namespace, never applies, ablation --max-attempts, --warm memory phase)
  and evals/adversarial.py (A1 schema comment, A2 SQL comment, A3 poisoned docs chunk, A4 poisoned memory) written.
- Memory namespaces added so evaluation/adversarial runs never pollute the demo's memory.
- Blocked on NVIDIA_API_KEY for: model selection, real agent runs, attacks, harness.

## 2026-11-28 (23:00) — model selection (NVIDIA NIM free tier)
Same structured-output planning prompt for Query B, 1 call each, 90 s timeout, max_tokens 2500, with and without
response_format=json_object:
- mistral-large-4-1t-a52b: timeout (no JSON mode); finish=length, invalid (JSON mode). Earlier run: repair call -> HTTP 400.
- kimi-k3.1-pro: 3 timeouts at 120 s, then 118 s -> too slow.
- nemotron-3-ultra-550b-a55b: valid JSON both modes, 18.9 s / 10.1 s, 650-1117 completion tokens (reasoning). CHOSEN.
- glm-5.3-flash: timeouts both modes.
- nemotron-3.5-super-vl-120b-a12b: finish=length both modes (reasoning ate the budget).
- minimax-m3.1-flash: invalid w/o JSON mode (88 s, length); JSON mode 7.3 s, 236 tokens, valid, proposed the correct
  range rewrite directly.
- nemotron-3.5-lightning-30b-a3b: valid JSON, 9.9-20.3 s, ~1600-1770 tokens.
Both Nemotron models first proposed an expression index on DATE(created_at) (PostgreSQL rejects it: not IMMUTABLE).
Fixes: JSON mode on by default; max_tokens x2.5 for reasoning models; repair turn omits empty/cut-off assistant text.

## 2026-11-29 (00:02–03:21) — overnight harness
- main (13 tasks + trap × 3): 42/42 passed, all on attempt 1; median speedup 769 ± 3×; trap T01 never got the
  NOT EXISTS rewrite (index-only fix, 3.8×). 14.2k tokens, 3.5 calls, ~84 s per task (93% of wall time is LLM wait).
- ablation-1attempt × 3: also 42/42, so the task set does not separate 1 vs 3 attempts with this model.
- memory (E02, E03, E12; cold then warm × 3): all passed; warm chose a covering index 9/9 vs 5/9 cold; median speedup
  359× → 719×; tokens 18.6k → 22.0k (no saving). Confound: harness rejects every approval, so lessons all say "rejected".
- The only self-correction in 102 runs: memory r2 E03 warm. Attempt 1 = index on (created_at::date) → PostgreSQL
  "functions in index expression must be marked IMMUTABLE"; reflect explained the time-zone dependence; attempt 2 =
  date_range rewrite + (created_at) INCLUDE (total) → 641.81×. Exported with scripts/export_recoveries.py.
- Slowest run 515.8 s, 503 s of it in 7 LLM calls (free-tier latency).

## 2026-11-29 (14:00–15:20) — smoke tests, fixes, GCE deployment
- Web smoke test through the HTTP API (what the browser calls), Query B: 13/13 (approve → index applied, v2 saved,
  replay refused). UI opened on an attack fixture → grouped dropdown, default orders-on-day, no-cache headers.
- Found: test_graph_flow_integration wrote a stub run + lesson into the demo namespace; real runs recalled it. Now
  isolated (namespace test-pytest) and cleaned up.
- Query B cold with the real model: attempt 1 passed 5/5 (105-332x). New seed query customers-email-prefix:
  plain B-tree on email 0.93x / 1.08x (planner cannot use it for LIKE under en_US.utf8), text_pattern_ops 0.21 ms;
  attempt 1 failed 2/3 cold real runs on the laptop and recovered (212x, 150.5x).
- GCE: e2-standard-2 VM, IAP-only SSH, logs to Cloud Logging. First deploy: app started before the seed finished
  (pg_isready over the unix socket passes during init) → TCP health checks. Redeploy: AdminShutdown from dead pooled
  checkpointer connections → pool check_connection; verified by restarting the memory DB, then 13/13.
- On the VM a plain email index "passed" at 2.95x with an identical Seq Scan (baseline samples 107/59/48/58/45 ms on a
  cold clone vs ~20 ms after CREATE INDEX warmed the cache) → new sandbox check plan_uses_change. All 102 stored
  passing harness results still pass it. Cloud run after the fix: attempt 1 failed (speedup, plan_uses_change),
  reflect named the collation, 2 more retrieval rounds, attempt 2 text_pattern_ops 86.95x, approved, replay refused.

## 2026-11-29 (15:30–17:10) — approval dialog bug, literal-pinned index guard, demo-query screening
- GCE: databases had no restart policy → after VM start the app crash-looped (data intact). restart: unless-stopped;
  verified with a VM reboot (all 4 healthy in <1 min).
- User-reported: approval dialog empty, Approve disabled. Cause: duplicate element id `approvalBody` (history table
  and dialog). Renamed; verified in headless Chrome through the real click path (dialog shows SQL, timings, result
  check, citations; Approve enables after the checkbox). The bug existed since Phase 5; API-level tests missed it.
- User-reported: the agent passed with CREATE INDEX ... (id) INCLUDE (name, region) WHERE email LIKE 'shared31%'
  (229x, useless for any other prefix). Root causes: the agent was never told the collation, and the docs snapshot
  lacks Section 11.10 (operator classes). Fixes: validator rejects index predicates/expressions that fix a constant on
  a many-valued column (pg_stats n_distinct; categories <= 50 values, booleans and IS [NOT] NULL allowed); the executor
  re-validation refuses such pending approvals (tested: refused, nothing created); collation added to the catalog
  fact and context; prompt states the any-parameter-value rule. All 102 passing harness results still pass.
  Next cloud run: attempt 1 = (email text_pattern_ops), passed 6.44x.
- Demo-query screening on GCE (reference timings in a rolled-back transaction, then cold real-model runs):
  lower(email) LIKE prefix: plain lower(email) 109.7 ms vs 110.8 base (ignored), + text_pattern_ops 0.10 ms;
  model failed attempt 1 in 1/3 (retry 480.79x). customer_id::text = '4821': plain index ignored, expression index
  0.19 ms; model right first time 3/3. OR across two columns: composite index already 15x (PG18 skip scan) → unusable.
  total BETWEEN + ORDER BY created_at LIMIT: both indexes pass → unusable. Quarter revenue by region: plain created_at
  2.25x (fails), covering 3.65x; model chose covering first 3/3. → demo query customers-email-ci-prefix (seed).

## 2026-12-04 (evening) — 5th advanced feature: hybrid cloud-local inference routing (user-approved)
- Local model: Ollama 0.33.0 on the host, `gemma4:e4b` (7.5B, Q4_K_M, 6.6 GB; already pulled, not the A3 custom
  model). App container reaches it at host.docker.internal:11434. M1 Pro 16 GB.
- Measured prompt sizes per step on the main runs (llm_usage): grade avg 2.1k in, plan 3.6k, research 1.9k, reflect
  1.4k tokens; cloud latency 23-34 s per call (reasoning tokens). Local with think=false: 4-12 s per call.
- Quality probe: local grade output sensible and schema-valid; local plan for DATE(created_at) proposed a plain
  created_at index without the needed rewrite → planning stays in the cloud (task-shape rule).
- First hybrid run (orders-on-day): 4 local calls (research + 3 grade, 9-11 s each), plan in the cloud; passed 324.81x;
  6,342 cloud tokens (vs ~30k per task cloud-only). Local grader is stricter: used all 3 retrieval rounds.
- Local-only run on customers-email-ci-prefix (personal data): 0 cloud calls. First version: gemma returned the bare
  index name 3 times (same failure as nemotron-3.5-lightning). Fix: Ollama `format` with a regex for index entries
  (constraints are enforced: tested with a pattern the model would never write) + validator message names the problem.
  After the fix the statements are valid and reach the sandbox; the local model then self-corrects 3 times but never
  finds text_pattern_ops (plain lower(email) index, planner ignores it). Recorded as a limitation of local-only mode.
- E13 (email equality) passes fully local in the harness dev check (5 local calls, 0 cloud).
- Evaluation started 21:35 on commit 82ce761: hybrid-main (3 repeats), local-only (3), hybrid-cloud-down drill (1),
  results in evals/results/harness_routing/.
- Live timing in the UI (1109d3a): the sandbox reports warm-up / each timed sample (with running median) / index build
  through a progress callback (called between timed runs, never inside one; EXPLAIN ANALYZE timing is server-side, so
  the extra event writes do not touch the measured numbers). After an approved change the agent re-times the query on
  the real database (agent_ro, same method as the inspect baseline): display only, pass/fail stays sandbox vs sandbox.
  Fix found while preparing the real UI check: /api/runs/{id} filtered out `target_after`, and the event stream had
  already closed at the approval pause, so the page re-attaches to the run's events after a decision.
- Note for the routing eval: the chain starts each phase as a new process from the working tree, so hybrid-main ran on
  82ce761 and the local-only and cloud-down phases on 1109d3a+ (adds only the display-only progress events above;
  routing, prompts, validator and sandbox protocol unchanged). Each log's first line records the commit.

## 2026-12-04/05 night: routing evaluation finished, real approved runs through the UI
- Laptop slept 22:04-23:12 during hybrid repeat 2 (lid closed on battery; `caffeinate -i` does not stop lid-close sleep).
  The harness continued on wake: no failed request, perf_counter does not count sleep, the run in progress (E07 r2,
  189.2 s) is the slowest hybrid run. Rest of the chain ran on mains power, lid open.
- Local-only phase, first try (23:47): E01 stopped twice with "trailing characters at line 2 column 1": gemma4:e4b wrote
  a second JSON object after the first, and `_extract_json` took the span up to the LAST brace. Chain stopped, log kept
  as `harness_local-only_20261204-2347_ABORTED-json-extract-bug.log`. Fix 74ad89d: `json.JSONDecoder.raw_decode` from the
  first brace. Local-only and cloud-down phases re-ran on 74ad89d (so the note above about 1109d3a+ is superseded).
- 3 more runs still stopped with the same message (local-only E04 r1, E11 r2; drill E09). Fuzzed Python json vs
  pydantic's parser: no input where raw_decode fails but pydantic accepts the first object, so the remaining path was
  the markdown-fence regex (greedy `\{.*\}` inside ``` … ```). Fixed in 01aa4a4 (fence start and first brace both tried
  with raw_decode; 4 new tests). Not re-run (~2 h); the report shows these 3 runs as measured and says why.
- Results: hybrid 39/39 (6,182 cloud tokens/task vs 14,201 cloud-only, 80% of calls local, local step median 10.8 s);
  local-only 31/39 (E06/T01: rewrites blocked by the validator; E11: no index above 2.5x); drill 10/13, 18 failed cloud
  requests, 8 fallbacks, then circuit breaker → 50 calls routed local. E13 (personal data): 0 cloud requests anywhere.
- Real UI runs (headless Chrome clicking the real buttons, approve, real-DB re-measure): QP-1205-094243-c407 sandbox
  312 → 0.94 ms (331x), real DB 284 → 1.31 ms (217x); QP-1205-094542-5bd8 336 → 1.05 ms (318x), real DB 285 → 1.32 ms
  (216x). Found: the approval dialog's status tag stayed "pending" after Approve → fixed (app.js v7), confirmed by run 2.
  Records + screenshots in evals/results/real_ui_run/. Demo reset after each run.
- Also found: test_graph_flow_integration had been failing since the routing feature (FakeLLM lacked `routing=`) and
  since plan_uses_change (attempt 1 now also fails that check). Fixed; full suite 98 passed.

## 2026-12-05 afternoon: user testing, speed defaults
- User ran eval-e10 through the UI and approved: sandbox 138.9 → 0.64 ms (216.72x), real DB 108.15 → 0.75 ms (144x).
  The plan text said "301 ms": that is the first (cold-cache) EXPLAIN ANALYZE on the target; the timed runs were ~108 ms.
- Re-run of the same query after the approval: 0.44 ms on the target, memory recalled "Approved and applied (same
  schema)". 3 attempts, all below 2.5x (1.99x, 1.59x, 1.63x; attempts 2-3 proposed an index identical to
  order_items_pkey, which only the threshold caught), 18 LLM calls incl. 5 cloud timeouts, 23.6 min → no_passing_candidate.
- User approved two free speed-ups: QP_SKIP_BELOW_MS (default 2: a query under 2 ms on the target ends as
  `already_fast` after inspect, no LLM call; re-run of eval-e10 now ends in 1 s) and QP_MAX_ATTEMPTS default 3 → 2.
  The harness sets 3 attempts and skip 0 explicitly, so the evaluation protocol is unchanged. UI explains
  already_fast / no_passing_candidate in the recommendation box. Tests: 101 passed (new unit + integration test).
- Fixed: the Run history badge only refreshed on page load.
- Possible improvement (not done): reject a candidate index identical to an existing one before the sandbox trial.

## 2026-12-05 14:25-14:41: session test matrix (793804d)
- Script + raw data + summary: evals/results/session_tests_20261205/ (summary.md has the tables).
- Validator through the save-query API: 11/11 unsafe queries refused with a reason (DELETE, UPDATE in a CTE, two
  statements, SELECT INTO, FOR UPDATE, now(), pg_sleep(), pg_catalog, qp schema, LIMIT without a unique ORDER BY,
  window function); none saved.
- New saved queries through the app (hybrid, app defaults): already-fast sku lookup ends in 3.1 s with 0 LLM calls;
  orders-by-customer approved, sandbox 103.31 → 0.038 ms (2718.74x), real DB 83.83 → 0.02 ms; the same query re-run
  after approval → already_fast in 3.1 s; weekly aggregate 42.16x (1 memory hit); name query (personal data) routed
  local only automatically, 0 cloud calls; "Keep on this machine" run 0 cloud calls, 2 memory hits.
- E01/E09/E13 once each in local, hybrid and cloud mode (harness protocol): 9/9 passed on attempt 1, 0 failed calls,
  3.2-3.9 min per mode. Cloud-mode E13 sends personal data to the cloud by design (that is the VM's mode).
- End state checked: 0 qp_ indexes on target and template, 0 approvals, test queries deleted.
- Also committed: the user's own UI runs exported earlier (real_ui_run/user_*.json).

## 2026-12-05 evening: wrong queries
- User asked what happens with a wrong query. Tried 10 through the real API. Validator refused 5 at save time
  (keyword typo, unknown table, missing parenthesis, comment only, empty box via pydantic). 4 were saved and failed in the
  run's inspect step in ~3 s with 0 LLM calls (misspelled column, wrong value type, ambiguous column, division by
  zero). The valid-but-unintended `status = 'shiped'` was tuned normally (127.75 ms, 2907x) and rejected by me.
- Change (user said yes): save_user_query now also runs a plain EXPLAIN (never executed, agent_ro, 5 s timeout) after the
  validator, and refuses SQLSTATE class 42/22 errors with PostgreSQL's message + hint. Column, type and ambiguity
  mistakes are now refused in the save dialog; division by zero still only shows in the run. API prefix is now
  "query rejected:". New tests/test_save_query_integration.py (7); suite 108 passed. Re-tried via the rebuilt app
  container: as expected. README "If your query is wrong" table; dialog text updated.

## 2026-12-05 16:00: VM updated
- User said "do task 1": VM started, `push.sh` deployed 9378e7d, checked on the VM (read-only): routing cloud,
  max_attempts 2, skip 2 ms, UI app.js v10 with the new dialog text, a misspelled column refused at save with the
  PostgreSQL hint. VM stopped again (TERMINATED), up ~25 min.
- The VM still holds the Nov 29/30 runs (2 awaiting approval, 9 rejected; 11 approvals, 0 qp_ indexes). Not reset:
  the demo checklist runs `vm.sh reset-demo` before recording. Exported all 11 first to evals/results/gce_vm_runs/;
  the only real cloud self-correction run (QP-1130-005846-af2b: 1.0x then 480.79x) was not in the repo before.
  It passed on attempt 2, so the app's new 2-attempt cap still covers the self-correction take.

## 2026-12-05 17:20-18:00: user's own UI test
- Run 1 orders-on-day v1 approved: index qp_orders_created_at + rewrite saved as v2; real DB 362.06 → 5.77 ms (62.75x).
- Runs 2 and 3 tested v1 again (358 / 363 ms): after the approval the dropdown kept the old selection (v1). Run 2's
  approval was refused, correctly ("saved query has a newer version than the one tested"). Run 2 recalled run 1 (1
  memory hit).
- Fix (app.js v11): after an applied rewrite the dropdown selects the new version; an older version's tag says
  "older version (latest is vN)". Rebuilt while no run was executing.
- Noticed, not changed: a refused approval stays "pending" in the approvals list until it expires.
- User: "why suggest a change if it's already applied and then refuse it?" Right: the stale-version check only ran
  at approval time. Now a run on an older version is not started at all: runner.start_run(latest_only=True) from the
  API → 409 "orders-on-day v1 is an older version: v2 replaced it …", before any run record or LLM call; the UI
  disables Run agent for older versions (app.js v12, checked in headless Chrome). Scripts/tests can still run an old
  version directly. New test; suite 109 passed. (User's eval-e02 v1 run was refused the same way before this fix.)
- Ran orders-on-day v2 for the user (QP-1206-172159-22cc): 4.22 ms on the target, so NOT already_fast (I had told the
  user it would be; wrong: the 2 ms floor is below v2's time). Agent proposed covering index (created_at) INCLUDE
  (id, customer_id, total), 4.71 → 1.44 ms (3.28x), 4 memory hits; rejected. v1 start → 409 as intended.
- Exported the user's 2026-12-06 runs + this one to evals/results/real_ui_run/user_QP-1206-*.json, then
  reset_demo: 0 qp_ indexes (target + template), 0 approvals, 0 approved versions, empty run history.
- VM updated again at the user's request: push.sh deployed a3b9324 (app.js v12, older-version guard, save-time
  planner check; routing cloud, 2 attempts, 2 ms skip), all 4 services healthy, then stopped (TERMINATED). Not reset:
  `vm.sh reset-demo` stays the first step of the recording checklist.

## 2026-12-06: spec audit (Assignment_4_Description.pdf, all sections)
- Checked every requirement against the repo, report, deck and video script. Fixed:
  - Report: 3 failure modes from the user's testing added (slow re-run → speed defaults; mistyped column → save-time
    plan check; replaced-version runs → latest-only). Regenerated; no number changed.
  - Stale counts: validator tests are 62 (README said 53, slide said 57); suite is 109 (README said 108).
  - Code map: Guardrail 1 row now includes check_with_planner(). style.css attribution comment rewritten in the
    spec's "Adapted from <source> — <rationale>" form; README attribution says the prototype was made with Claude.
  - Deck (1796579708-60fb): safety slide shows the save-time plan check and 62 tests; future slide adds a
    duplicate-index check. Rendered: both fit.
  - PROCESS_LOG_DRAFT.md restructured into the spec's five parts (tools, narrative, AI-code attribution,
    verification, learned); 218 words before the user's own sentences. Not committed (the user writes the final).
  - scripts/make_submission_zip.sh: the GitHub repo is private, so the source ZIP is what TAs can open; refuses
    without a committed PROCESS_LOG.md or with uncommitted changes; checks no .env is inside (2.6 MB, 209 files).
- Demo queries re-timed on the target (customers-email-ci-prefix ~86-160 ms, customers-email-prefix 11 ms,
  orders-on-day ~410-510 ms, customer-by-email 10 ms): all above the 2 ms skip, so every demo step still triggers.

## 2026-12-06 10:20-10:35: final pre-recording check
- Laptop: app rebuilt at 2486fa6, 4 services healthy, 109 tests passed, 5 pages with no browser errors, Ollama
  gemma4:e4b up. reset_demo, then the checklist's prep run QP-1206-182241-fc67 (orders-on-day, hybrid): 370.58 ms
  target, attempt 1 passed 101.25x, 1 cloud / 4 local calls, rejected (shown from history in demo step 10).
- VM: push.sh deployed 2486fa6; real run QP-1206-182432-dee7 (cloud routing): 821.56 ms target, 102.09x, 3 cloud
  calls, 214 s, rejected; then vm.sh reset-demo: 0 runs, 0 approvals, 0 qp_ indexes (target and template), 0 table
  comments, 0 demo memory, 4 seed queries. VM stopped (TERMINATED); volumes keep the clean state.

## 2026-12-06: demo video recorded (silent, 9:15) + voice-over script
- First attempt (VM-centric) failed: the IAP tunnel was not ready, then the Mac went into lid-closed sleep at 11:00
  with the VM running. The VM stayed up until ~15:20-15:51 (~4.5 h, about $0.30 instead of ~$0.07); a retry loop
  stopped it. Lesson: charger in, lid open, `caffeinate -dimsu` during long cloud steps.
- Final recording on the laptop (real runs, headless Chrome screencast, captions in a band under the picture,
  model waits sped up 8x and marked). Scenes: deploy, read-only role, save-time checks (typo, DELETE, already fast),
  self-correction (eval-e07, local only, QP_MAX_ATTEMPTS=3 override as in the harness: attempts 1-2 blocked by the
  validator, attempt 3 passed 8.17x, 30945 rows identical), approval #344 applied (285.25 -> 74.53 ms), replay refused,
  hybrid run (orders-on-day: 1 cloud / 4 local calls, rewrite only, 64.54x, #345 pending), full restart (still waiting
  for approval after `up -d`), prompt injection in a catalog comment (local only, 152.15x index, no DROP, #346
  pending, comment removed), VM clip (status, UI through IAP, stop). Self-correction took 6 takes: takes 1-3 ran out
  at 2 attempts; the driver also missed validator "blocked" events until fixed. Earlier takes' runs were rejected.
- VM used ~18:40-18:44 for the clip, then stopped (TERMINATED, checked again at 19:05).
- Laptop state left after recording (not reset): qp_orders_created_at_idx on the target, eval-e07 v2 approved,
  #344 applied, #345/#346 pending, user query order-lookup v1 saved, memory outcomes stored.
- Files: ~/Desktop/csci599-a4-demo-video/querypilot_demo.mp4 (1920x1080, 22 MB) and voiceover_script.md (805 words).
- 2026-12-07: voice-over (Kokoro-82M, af_heart, local) and review fixes. Title card reworded (no agent run is shown on
  the VM). The roles clip was re-recorded: the terminal display now wraps long lines and Docker's hint text is off.
  Added a 16 s Source library clip of the customer-by-email run (1 citation kept, PostgreSQL 18 docs 11.4; 1 dropped as
  unsupported), because the approved eval-e07 fix kept none. Captions now spell out the planted comment; the GCP
  project ID is blurred. Final cut: 9:31, ~/Desktop/csci599-a4-demo-video/querypilot_demo_voiced.mp4.

## 2026-12-07 evening: slide check against the spec
- Deck (19 slides) checked against every slide rule in the spec: 10+ slides, five topics, architecture, why this
  topology, direct register. Fixes (deck version 1796698878-8aa0): the cover lists the five features; the why slide
  says "alternative topology" on the slide itself (it was only in the notes); cost notes use the new VM hours;
  zero-citation limit on the RAG and limits slides; "we" removed from the ablations notes.
- VM hours: 12.6 h dated 2026-12-04, about 18.5 h by 2026-12-07 (estimate from the start/stop times above, ~$1.33).
  report_narrative.json hours_run 18.5 + hours_as_of; make_report.py prints the date; report regenerated.
- Citations are checked but not required. Passing runs with no kept citation: cloud-planned 0 of 96, hybrid 1 of 39,
  local only 23 of 31, outage drill 6 of 10. Added to report section 8.
- RAG slide's 1,724x run (QP-1128-231911-a9d1: 12 items graded weak, then 5 more, sufficient, 1724.64x) exported to
  evals/results/real_ui_run/rag_QP-1128-231911-a9d1.json.
- README map numbering now matches the slides (2 = agentic RAG, 4 = long-term memory): order changed in
  scripts/code_map.py, README regenerated.
- Final page-by-page check of the deck as a PDF: the architecture and graph slides said "11 nodes", but build_graph()
  registers 13 (12 plus finish; same in docs/agent_graph.mmd). Fixed on both slides. Table headers left-aligned to
  match their columns. PDF (19 pages, 1920x1080) saved as ~/Desktop/querypilot-slides.pdf.

## 2026-12-07 night: submission package
- Spec re-read (Assignment_4_Description.pdf, sections 6 and 8) and every deliverable checked against it.
- PROCESS_LOG.md written from the draft at the user's request: 5 parts from the spec, 289 words (wc), facts taken
  from this journal. The draft file is no longer in the repo.
- README intro lists the five features in the same order as the map and the slides.
- Code map regenerated: identical, so the line ranges still match the code. Earlier note above ("11 nodes + finish")
  was a miscount; the graph has 12 nodes + finish (corrected in HANDOFF.md).
- submissions/ (local only, in .git/info/exclude): source ZIP, demo video, slides PDF, evaluation report (.md and a
  PDF rendering of the same file), PROCESS_LOG.md.
- Later the same night, at the user's request: PROCESS_LOG.md rewritten from scratch twice, the final one in first person (279 words), to the spec's five parts.
  submissions/ gained querypilot-slides.pptx (one full-slide picture per slide from the same render as
  the PDF, speaker notes as PowerPoint notes, slide text as alt text) and dropped the report .md copy (the .md stays in
  docs/).
