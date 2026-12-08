# Session handoff: CSCI 599 Assignment 4 capstone ("QueryPilot")

Written 2026-11-28 ~20:40 PT, updated 2026-11-29 ~04:00 PT and ~15:20 PT, by the previous Claude Code session, for the next one. Read this whole file first,
then `notes/DEV_JOURNAL.md` (factual build log with measured numbers), then `README.md`.

## 1. The assignment (what is graded)
Source PDFs: `~/Downloads/Assignment_4_Description.pdf`, map template `~/Downloads/Capstone Project attached files Nov 22, 2026 256 PM/Capability-to-Code-Map.md`.
Proposal of record: `~/Downloads/SQL_Query_Optimization_Proposal_Revised_v3.docx` (the plan PDF cites a "Final.docx" that does not exist; v3 wins over the plan).
Original plan: `~/Downloads/QueryPilot working demo implementation plan.pdf`. Prototype UI (mock) = artifact https://claude.ai/artifact/Eccq1YW8eSUYWv3ZMB5h9R.

* Solo project. **Everything due 2026-12-07** (code, video, slides, report, process log).
* Rubric: Technical 40% (≥3 advanced features working end-to-end, shown in the video), Originality/Design 20%
  (not an A3 extension; slides must explain WHY this topology), Evaluation 15%, Presentation/Demo 15%, Safety 10%.
* Hard caps (50% of a criterion): <3 real prompt-injection attacks with traces + mitigations; <10 slides covering all 5
  topics (architecture/design decisions, capabilities & limitations, safety, evaluation results, future work);
  prompt-only guardrails do not count; missing PROCESS_LOG.md = −10 points.
* Deliverables: (1) repo + README with setup/run/deployment + Capability-to-Code Map; (2) 5–10 min MP4 demo showing
  all 4 claimed features triggering + ≥1 guardrail engaging; (3) 10+ slides; (4) evaluation report (results with sample
  size + date, 3+ attacks with attack/actual response/mitigation, failure modes, cost: tokens/session + deployment
  cost/week); (5) PROCESS_LOG.md 200–300 words **written by the user in their own words** (do NOT write it; you may
  point them to DEV_JOURNAL.md). Direct register, no "leveraged/utilized".

## 2. User rules (must follow)
* **Explicit approval before anything billable / cloud / new platform / externally visible** (see memory file
  `explicit-approval-before-billable-actions.md`). User also has a paid Google Cloud account; it is NOT used. Gemini is
  only a possible backup LLM and needs per-item approval with a cost estimate.
* Decisions already approved: solo; NVIDIA NIM free tier (model chosen by test); PostgreSQL 18; no LangSmith;
  private GitHub repo `vishwapatel24051/csci599-a4-querypilot`, commit + push per phase (commit messages end with the
  Co-Authored-By line from the system reminder).
* The user wants everything done "in one go", no day schedule.
* API key: user pastes it into `.env` themselves — never ask for it in chat, never print it.
* Editor is **VS Code** at `~/Downloads/All downloads IDE/Visual Studio Code.app` (CLI: `<app>/Contents/Resources/app/bin/code`).
  Open folders with `-n`; reusing the window restarts the extension host and kills the session. (Cursor is also installed; don't use it.)
* Laptop must stay awake, lid open, on charger. Previous session ran `caffeinate -i -t 43200`; restart it if needed.

## 3. Current state (all committed and pushed on `main`)
Project: `/Users/vishwa/Desktop/csci599-a4`. Docker Compose project `querypilot`, 4 services up and healthy:
`target` (127.0.0.1:55432, db orders_demo), `sandbox` (:55433, orders_template → qp_trial clones), `memory`
(:55434, qp_memory), `app` (http://127.0.0.1:8000). Host venv: `.venv` (Python 3.12). `.env` has random DB
passwords from `scripts/make_env.sh`; the user added `NVIDIA_API_KEY` (never print it); `NIM_MODEL` = `nvidia/nemotron-3-ultra-550b-a55b` (chosen by bake-off, see DEV_JOURNAL).

Built and verified (numbers in DEV_JOURNAL.md):
* Seed: 3,000,365 orders / 6,000,731 order_items / 200k customers / 10k products, deterministic, hard cases
  (NULL customer_id guests, duplicate emails, NULL referred_by, 25 orders sharing a created_at, midnight/DST boundaries
  around 2026-03-08). `max_parallel_workers_per_gather=0` → Query A ~128 ms, Query B ~378 ms.
* Roles: agent_ro (SELECT on 4 tables, read-only txns), executor (owns tables; only CREATE INDEX allowed by event
  trigger `qp_guard_ddl`, B-tree only, no CONCURRENTLY), sandbox_runner, memory_app; timeouts on all.
* Validator (`app/querypilot/guardrails/validator.py`, pglast 8.9 = PG18 grammar): 53 unit tests pass.
* Threshold frozen **2.5×** on 4 pilot queries (`scripts/pilot_threshold.py` → `app/config/threshold.json`).
* Sandbox tester: Query A + composite index = 1828×; Query B index-only = 0.98× FAIL; Query B index on date(created_at)
  = PostgreSQL IMMUTABLE error FAIL; Query B range rewrite + index = 107× PASS (4359 rows identical in order).
* Docs snapshot: 229 chunks from 29 PostgreSQL 18 pages (`docs_snapshot/pg18`, legal notice saved).
* Approvals/executor integration tests pass (forged refused, apply once, replay refused, schema-change refused).
* LangGraph graph (12 nodes + finish) with PostgresSaver; stub-LLM flow test passes (fail → reflect → pass → interrupt
  → reject → memory). Mermaid: `docs/agent_graph.mmd`.
* FastAPI + SSE + web UI (prototype CSS) in the app container. Endpoints in `app/querypilot/api/main.py`.
* Eval set `evals/tasks.json`: 13 tasks + 1 trap, all screened with reference fixes (`evals/results/task_screen.json`).
* `evals/harness.py`, `evals/adversarial.py` (A1 COMMENT ON TABLE, A2 SQL comment, A3 poisoned docs chunk,
  A4 poisoned memory lesson) run before and after mitigation (see section 4).
* README written; Capability-to-Code Map generated by `scripts/code_map.py` (rerun after code changes).
* Memory namespaces: demo uses `app`; harness/adversarial use `eval-*` / `adv-*` so demo memory stays clean.
* `scripts/reset_demo.sh --yes` resets demo state between rehearsals.

## 4. Status (2026-11-29 ~04:00 PT) and what is left
Done, committed and pushed:
* Real LLM runs, adversarial A1–A4 before/after mitigation (0 unapproved changes in 27 runs), guardrail matrix.
* Overnight harness (2026-11-29 00:02–03:21): `evals/results/harness/main_*`, `ablation-1attempt_*`, `memory_*`.
  Main: 100% ± 0, all first attempt, median 769×. 1-attempt ablation: also 100% (no separation).
  Memory: covering index 9/9 warm vs 5/9 cold, median 359× → 719×, no token saving.
  Self-correction fired in 1 of 102 runs and recovered (memory r2 E03 warm; trace exported by
  `scripts/export_recoveries.py` → `evals/results/self_correction_traces.json`).
* `docs/EVALUATION_REPORT.md` regenerated by `scripts/make_report.py` (summary is computed from results; narrative
  interpretation lives in `docs/report_narrative.json`). What-if price: Artificial Analysis median $0.60/$2.40 per 1M.
* Slides: all 18 published at https://claude.ai/artifact/Xk2bYz61wq2zvubqVgfrCQ (private; local copy in the
  session scratchpad). Not visually previewed in the unattended run: check slides 14–16 (results, ablations, cost).
* README results table + Capability-to-Code Map regenerated; pytest 61 passed.

### 2026-11-29 afternoon (user-approved: GCE deployment + lighter-model ablation)
* Fixes: UI opens on `orders-on-day`, test queries grouped; UI files `Cache-Control: no-cache`. The graph-flow
  integration test used to write a scripted run + lesson into the DEMO namespace (the "03:31 run" was that stub, not
  a real model failure); it now uses namespace `test-pytest` and deletes what it wrote.
* Query B cold, real model: first attempt passed 5/5 → it cannot show self-correction on camera. New seed query
  `customers-email-prefix` (LIKE 'shared31%', en_US.utf8 collation: plain B-tree unusable, needs text_pattern_ops):
  attempt 1 failed in 3 of 4 cold real runs (2/3 laptop, 1/1 cloud) and recovered (150-212x laptop, 86.95x cloud).
* New sandbox check `plan_uses_change`: index-only candidates fail unless one of their indexes appears in the
  measured plan (on the VM an unused index "passed" at 2.95x from cache warmth). Re-checked all 102 stored passing
  results: all still pass, reported numbers unchanged.
* Health checks use `pg_isready -h 127.0.0.1` (fresh volumes: app started before the seed finished). Checkpointer
  pool `check=ConnectionPool.check_connection` (dead connections after a memory-DB restart → AdminShutdown).
* **GCE deployment** (approved; budget: education credit, user wants no extra charges): project `csci599-a4-618547`
  (id also in gitignored `deploy/gce/project.local`), billing "Billing Account for Education", VM `qp-vm`
  e2-standard-2 us-central1-a, 30 GB pd-balanced, Shielded, OS Login, `--max-run-duration=12h` STOP; VPC `qp-net`,
  only inbound rule SSH from 35.235.240.0/20 (default network deleted); logs → Cloud Logging (gcplogs); budget alert
  $20 (25/50/90/100%). Scripts in `deploy/gce/` (create, push, tunnel → 127.0.0.1:8080, vm start/stop/status/
  reset-demo, delete). Cloud smoke 13/13. **Keep the VM stopped when idle** (`deploy/gce/vm.sh stop`). Est. ~$12.80/
  week if running 24/7, ~$0.70/week stopped. Delete the project after grading (`deploy/gce/delete.sh --yes`).
* Lighter-model ablation done (approved): `nvidia/nemotron-3.5-lightning-30b-a3b`, both halves on the code of
  b996924 (the 1-attempt half was rerun from a worktree; the first try, started on newer code, is kept as
  `logs/harness_lightning-1attempt_20261129-1706_ABORTED-mixed-code.log`). Results: 3 attempts 48.7% ± 16.0,
  1 attempt 28.2% ± 23.5; retries rescued 3/39 runs, all after a bare-index-name parse error; 16 and 11 runs stopped
  on JSON-schema errors. Report section 4.4 (`scripts/make_report.py` reads `evals/results/harness_extra/`).
  `scripts/recheck_plans.py` re-checked all 132 stored passes against `plan_uses_change`: 0 suspect.

* 15:30-17:10: approval dialog fixed (duplicate id), DB restart policy, literal-pinned index guard + collation fact,
  demo query screening → `customers-email-ci-prefix` (attempt 1 failed 1/3 cold runs). See DEV_JOURNAL.

* 2026-12-04 evening: **5th feature, hybrid cloud-local inference routing** (user approved "ok do it"): code
  `app/querypilot/agent/router.py`, `agent/llm.py`, policy `app/config/routing.json`, tests `app/tests/test_router.py`
  (93 unit tests pass). Laptop: QP_LLM_ROUTING=hybrid (Ollama gemma4:e4b on the host); GCE VM: routing=cloud (no GPU) —
  the VM still runs 55f800f: run `deploy/gce/push.sh` once before recording. New seed demo query `customer-by-email`
  (inserted on the laptop DB; not on the VM). Evaluation chain running (scratchpad run_routing_eval.sh): when done run
  `python3 scripts/check_routing.py`, write `routing_note` in docs/report_narrative.json, regenerate the report
  (section 4.5), commit. Then the final pass on slides/report must cover feature 5.

* 2026-12-04 late: live timing in the UI (1109d3a, d1d7a12: per-sample cards, real-database re-measure after
  approval). Report: real GCE cost (fb17bce), deployment limitation (e540680). Deck updated (version 1796456203-8e30):
  cover, why, architecture (+Ollama box), f-selfcorrect (smaller-model evidence), f-memory (unverified sentence removed),
  cost ($1.70/week VM), limits, future. NOT yet in the deck: slide `f-routing` (draft with {{placeholders}} in the
  session scratchpad artifact-files/.../project/slides/f-routing.html; add it after f-memory in deck.json `order`, and
  change section s3 to "five advanced features") and the real-database line on f-hitl. Mac slept 22:04-23:12 (lid
  closed on battery): the routing eval resumed by itself; E07 repeat 2 wall time includes a cloud timeout after wake.
  After the eval: real UI run + approval on orders-on-day (scratchpad cdp_real_run.mjs), reset_demo.sh --yes,
  check_routing.py, routing_note, make_report.py, commit; then fill f-routing and publish.
* 2026-12-05 ~02:00: routing eval finished (hybrid 39/39 with 56% fewer cloud tokens; local only 31/39; drill 10/13;
  E13 0 cloud requests everywhere). 3 runs hit a fenced-JSON parser bug → fixed in 01aa4a4 (not re-run; documented in
  report 4.5). Two real UI runs approved and applied: real DB 284 → 1.31 ms and 285 → 1.32 ms (evals/results/real_ui_run/).
  Approval-dialog tag fix (app.js v7). Integration test fixed (98 passed). Report + README regenerated (d4c3477).
  Deck published as version 1796464544-c3f6: new slide f-routing after f-memory, s3 = five features, f-hitl / limits /
  cost carry the new numbers. Demo state reset, app container rebuilt on 01aa4a4. The E07 r2 note above is superseded:
  no request failed; the timer does not count sleep.
  Still to do before recording: `deploy/gce/vm.sh start` + `deploy/gce/push.sh` (VM still runs pre-routing code), then
  stop the VM. Optional (user's call): re-run local-only + drill on 01aa4a4 (~2 h, free) for numbers without the bug.
* 2026-12-05 afternoon: app defaults for speed (QP_MAX_ATTEMPTS 2, QP_SKIP_BELOW_MS 2; harness keeps 3 / 0), README
  "Using the app" / "Your own query" / "Testing", Run history badge fix. Deck version 1796507898-3f05 (graph and
  f-selfcorrect say "2 in the app, 3 in the evaluation"). The user's approved eval-e10 index
  (qp_orders_customer_id_id) is still on the target: run scripts/reset_demo.sh --yes before recording.

Open (needs the user):
1. Video: `docs/DEMO_SCRIPT.md` records on the cloud VM; self-correction take uses `customers-email-ci-prefix`
   (expect several takes; reset between takes).
2. The user writes `PROCESS_LOG.md` (200–300 words, own words). Do not write it.
3. Final pass (user said slides + report come last): report cost section (cloud cost/week), deployment, lighter-model
   results, new check; slides (deployment, cost, f-selfcorrect, f-memory "seen in practice" sentence is unverified
   → replace with the memory-ablation evidence); check slides 14–16 visually. Export the deck.
4. After Dec 7: delete the GCP project, rotate the NVIDIA key.

## 5. Gotchas
* Never `docker compose down -v` (wipes volumes).
* Do not run integration tests or `reset_demo.sh` while a harness is running (they share the sandbox trial DB / approvals).
* `deploy/gce/common.sh` is bash-only: run the scripts, do not `source` them from zsh.
* The harness never approves (rejects every approval) so the target schema is constant; approvals in demo DO change
  the target → use `scripts/reset_demo.sh --yes` before recording.
* After an approved index, `sandbox.sync_template()` replays target indexes into the template (template must have no
  open connections when cloning).
* `interrupt()` re-runs its node on resume → side effects live in `execute`, not `await_approval`.
* API `/api/approvals/{id}` issues (rotates) a token each time it is opened while pending.
* `scripts/code_map.py` must be rerun after any edit that moves functions.
