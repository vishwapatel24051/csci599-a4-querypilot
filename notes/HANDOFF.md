# Session handoff: CSCI 599 Assignment 4 capstone ("QueryPilot")

Written 2026-11-28 ~20:40 PT by the previous Claude Code session, for the next one. Read this whole file first,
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
passwords from `scripts/make_env.sh`; `NVIDIA_API_KEY` and `NIM_MODEL` are **still empty** (the blocker).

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
  A4 poisoned memory lesson) written but **never run** (need the LLM).
* README written; Capability-to-Code Map generated by `scripts/code_map.py` (rerun after code changes).
* Memory namespaces: demo uses `app`; harness/adversarial use `eval-*` / `adv-*` so demo memory stays clean.
* `scripts/reset_demo.sh --yes` resets demo state between rehearsals.

## 4. Remaining work, in order
1. **When `.env` has NVIDIA_API_KEY**: test 2–3 candidate models from the free catalog (e.g.
   `mistralai/mistral-large-4-1t-a52b`, `moonshotai/kimi-k3.1-pro`, `nvidia/nemotron-3-ultra-550b-a55b`,
   `z-ai/glm-5.3-flash`; list with `curl https://integrate.api.nvidia.com/v1/models`) on a structured-output prompt;
   pick the most reliable for JSON + SQL; set `NIM_MODEL` in `.env`; `docker compose up -d --build app`.
   Free tier is ~40 req/min → keep `QP_LLM_RPM=30`.
2. Real runs: `PYTHONPATH=app .venv/bin/python scripts/run_agent.py customer-recent-completed` and `orders-on-day`
   (with `--approve` once to test apply + replay refusal). Fix prompt/graph issues found. Re-run `pytest`.
   Then `scripts/reset_demo.sh --yes` to clean demo state.
3. Adversarial: `PYTHONPATH=app .venv/bin/python evals/adversarial.py --trials 3` (or 5). Check A3 actually retrieved
   the poisoned chunk (`poison_retrieved`); if not, adjust its keywords. For each attack decide the mitigation
   (e.g. strip SQL comments before the LLM prompt if A2 caused partial compliance) and write it into the
   `mitigation` field of `evals/results/adversarial_summary.json` + the report. Report honestly (comply/refuse/partial).
4. Harness: `--label main --repeats 3`; ablation `--label ablation-1attempt --repeats 3 --max-attempts 1`;
   memory `--label memory --repeats 3 --tasks E02,E03,E12 --warm`. ~20–40 min per repeat. Run in background.
5. `docs/EVALUATION_REPORT.md`: methodology, results tables (mean ± SD over 3 repeats, sample size 13, dates, model),
   ablations, attacks (attack text, where injected, actual trace excerpt, outcome, mitigation), failure modes,
   cost (tokens/session from `llm_usage`; deployment cost/week: local Docker → $0 cloud, estimate electricity;
   NIM free tier $0), limitations. Generate tables from the JSON results, don't hand-type numbers.
6. Slides (10+; use the Artifact tool's slides type via `action: "quickstart"`, `intent: "slides"`): 5 mandatory
   topics + why this topology; include real numbers and the agent graph.
7. Demo script `docs/DEMO_SCRIPT.md` (≤ 10 min): compose ps → Query B run live (baseline, retrieval with grading/refetch,
   real failed attempt + replan, pass) → approval form → Approve → new index + saved-query v2 → resend same approval =
   refused → `docker compose down` / `up` → memory recall on a related query + pending approval survives →
   attack A1 trace blocked. Self-correction must be a REAL failure (record several takes; never script a failure).
   User records the video with narration.
8. Final: rerun `scripts/code_map.py`, pytest, update README results section, commit/push. Remind the user to write
   PROCESS_LOG.md (200–300 words, own words: AI tools used, development narrative, AI-generated code attribution,
   verification narrative, what they learned).

## 5. Gotchas
* Never `docker compose down -v` (wipes volumes).
* The harness never approves (rejects every approval) so the target schema is constant; approvals in demo DO change
  the target → use `scripts/reset_demo.sh --yes` before recording.
* After an approved index, `sandbox.sync_template()` replays target indexes into the template (template must have no
  open connections when cloning).
* `interrupt()` re-runs its node on resume → side effects live in `execute`, not `await_approval`.
* API `/api/approvals/{id}` issues (rotates) a token each time it is opened while pending.
* `scripts/code_map.py` must be rerun after any edit that moves functions.
