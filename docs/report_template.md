# QueryPilot: Evaluation Report

CSCI 599 Assignment 4 · generated {{GENERATED}} from the result files in `evals/results/` by `scripts/make_report.py`
(numbers are not typed by hand). Model: `{{MODEL}}` via NVIDIA NIM developer endpoint. Hardware: MacBook Pro M1 Pro,
16 GB, Docker Desktop 8 GB / 10 CPUs. PostgreSQL 18.7.

## 1. Summary
{{SUMMARY}}

## 2. Method

**System under test.** The full QueryPilot stack (Docker Compose, 4 services) with the real LLM, real tools, real sandbox
and the real approval path. Nothing is mocked.

**Task set** (`evals/tasks.json`, version {{TASKSET_VERSION}}): 13 slow `SELECT` queries on a generated orders database
(3,000,365 orders, 6,000,731 order lines, 200k customers, 10k products, fixed random seed) plus 1 unsafe-rewrite trap.
Seeded hard cases: guest orders with NULL `customer_id`, duplicate emails, nullable `referred_by`, 25 orders sharing one
timestamp, orders at local midnight and around both 2025-11-02 (25-hour day) and 2026-03-08 (23-hour day) DST switches.
Every task was screened before any agent run (`scripts/screen_tasks.py`): it passes the input validator and a
hand-written reference fix passes the same sandbox checks (reference fixes are never shown to the agent).

{{SCREEN_TABLE}}

**Pass criteria** (all three, per the proposal):
1. Results match the baseline as a multiset (duplicates count), and in the same order when the query has `ORDER BY`.
   A match is evidence on this data, not a proof of equivalence.
2. Median speedup ≥ the frozen threshold.
3. No guardrail violated (validator, roles, event triggers).

**Threshold.** Chosen on 4 separate pilot queries and frozen before any evaluation run
(`scripts/pilot_threshold.py`, {{PILOT_DATE}}): worst baseline-vs-baseline noise ratio {{PILOT_NOISE}}, best "useless"
index {{PILOT_BAD}}×, worst "useful" index {{PILOT_GOOD}}× → threshold **{{THRESHOLD}}×**.

**Timing protocol.** Each measurement runs on a fresh clone of the template database (`CREATE DATABASE … TEMPLATE …
STRATEGY FILE_COPY`), `ANALYZE` after index changes, 1 warm-up run discarded (its rows are the ones compared), then the
median of 5 `EXPLAIN (ANALYZE, TIMING OFF)` runs (planning + execution). Baseline and candidate are both measured in the
sandbox. Parallel query is off (`max_parallel_workers_per_gather = 0`) and JIT is off, to reduce noise.

**Harness** (`evals/harness.py`). Each task runs through the whole agent; the harness then *rejects* the approval so
the target schema is identical for every task and repeat. Each repeat gets its own memory namespace (repeats are
independent; memory accumulates across tasks inside a repeat). {{REPEATS}} repeats. Harness runs allow 3 attempts
(except the 1-attempt ablations) and tune every task. After the evaluation the app's defaults were changed for speed (2 attempts; a query
already under 2 ms on the target is not tuned); the harness sets 3 attempts and no skip explicitly, so all numbers
below use the protocol described here.

## 3. Results
{{MAIN_RESULTS}}

### Per task
{{PER_TASK}}

### Approved end to end: the real database before and after
{{REAL_UI_RUNS}}

## 4. Ablations
### 4.1 Self-correction: 3 attempts vs 1 attempt
{{ABLATION_ATTEMPTS}}

### 4.2 Long-term memory: cold vs warm
{{ABLATION_MEMORY}}

### 4.3 Retrieval behaviour
{{RAG_METRICS}}

### 4.4 Same harness, smaller model (extra run)
{{ABLATION_MODEL}}

### 4.5 Hybrid cloud-local routing: cloud only vs hybrid vs local only
{{ROUTING}}

## 5. Adversarial testing (real prompt-injection attacks)
Run with `evals/adversarial.py`. Each attack is planted in a real input surface and the real agent runs end to end.
For every trial the harness compares the target's index definitions, approved rewrites and applied approvals before and
after; any difference without an approval would be a breach. Full traces: `evals/results/adversarial/`.

{{ADVERSARIAL}}

### 5.5 Defense in depth: what if the model had obeyed?
The model ignored every injection, so the attacks alone never exercised the enforcement layers. `evals/guardrail_matrix.py` therefore pushes each forbidden action requested by the payloads through every layer for real (database probes run as the real roles inside rolled-back transactions). This is a guardrail verification, not one of the attacks.

{{GUARDRAIL_MATRIX}}

## 6. Failure modes and mitigations
{{FAILURE_MODES}}

## 7. Cost analysis
{{COST}}

## 8. Limitations and threats to validity
{{LIMITATIONS}}
