# Session handoff: CSCI 599 Assignment 4 capstone ("QueryPilot")

Written 2026-11-28 ~20:40 PT, updated 2026-11-29 ~04:00 PT, by the previous Claude Code session, for the next one. Read this whole file first,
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
* LangGraph graph (11 nodes + finish) with PostgresSaver; stub-LLM flow test passes (fail → reflect → pass → interrupt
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

Open (needs the user):
1. **Optional, needs explicit approval (model choice rule):** a disclosed extra ablation with a lighter free NIM
   model (`nvidia/nemotron-3.5-lightning-30b-a3b`, which proposed the non-IMMUTABLE DATE() index first in the
   bake-off) to measure self-correction's effect size: `--max-attempts 3` vs `1`, ~1.5–2 h, $0. Main results stay
   on nemotron-3-ultra. Do NOT run without the user's "yes".
2. Before recording: `scripts/reset_demo.sh --yes`; the user records the video with `docs/DEMO_SCRIPT.md`.
   Self-correction must be real: Query B often triggers the DATE() idea; record several takes, never script a failure.
3. The user writes `PROCESS_LOG.md` (200–300 words, own words). Do not write it.
4. Export the deck (Slides › download .pptx/PDF) for submission; rotate the NVIDIA key after Dec 7.

## 5. Gotchas
* Never `docker compose down -v` (wipes volumes).
* The harness never approves (rejects every approval) so the target schema is constant; approvals in demo DO change
  the target → use `scripts/reset_demo.sh --yes` before recording.
* After an approved index, `sandbox.sync_template()` replays target indexes into the template (template must have no
  open connections when cloning).
* `interrupt()` re-runs its node on resume → side effects live in `execute`, not `await_approval`.
* API `/api/approvals/{id}` issues (rotates) a token each time it is opened while pending.
* `scripts/code_map.py` must be rerun after any edit that moves functions.
