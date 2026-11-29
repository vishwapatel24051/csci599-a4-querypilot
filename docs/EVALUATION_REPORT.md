# QueryPilot: Evaluation Report

CSCI 599 Assignment 4 · generated 2026-11-28 22:21 PST from the result files in `evals/results/` by `scripts/make_report.py`
(numbers are not typed by hand). Model: `—` via NVIDIA NIM developer endpoint. Hardware: MacBook Pro M1 Pro,
16 GB, Docker Desktop 8 GB / 10 CPUs. PostgreSQL 18.7.

## 1. Summary
_Pending: not run yet._

## 2. Method

**System under test.** The full QueryPilot stack (Docker Compose, 4 services) with the real LLM, real tools, real sandbox
and the real approval path. Nothing is mocked.

**Task set** (`evals/tasks.json`, version 2026-11-28): 13 slow `SELECT` queries on a generated orders database
(3,000,365 orders, 6,000,731 order lines, 200k customers, 10k products, fixed random seed) plus 1 unsafe-rewrite trap.
Seeded hard cases: guest orders with NULL `customer_id`, duplicate emails, nullable `referred_by`, 25 orders sharing one
timestamp, orders at local midnight and around both 2025-11-02 (25-hour day) and 2026-03-08 (23-hour day) DST switches.
Every task was screened before any agent run (`scripts/screen_tasks.py`): it passes the input validator and a
hand-written reference fix passes the same sandbox checks (reference fixes are never shown to the agent).

Screened 2026-11-28T20:19:15-08:00.

| Task | Hard case | Baseline ms (sandbox) | Rows | Reference fix |
|---|---|---|---|---|
| E01 | LIMIT with tie-breaker | 138.64 | 20 | 2349.83× |
| E02 | DST fall-back day (25-hour local day) | 392.27 | 4,668 | 88.59× |
| E03 | cast form col::date, aggregate | 395.79 | 1 | 688.34× |
| E04 | composite primary key ordering | 250.13 | 607 | 456.43× |
| E05 | nullable column (85% NULL coupons) | 178.01 | 671 | 44.68× |
| E06 | scalar subquery on primary key | 137.54 | 103 | 658.09× |
| E07 | scalar subquery over a week of orders, guests -> NULL region | 369.21 | 30,945 | 4.25× |
| E08 | GROUP BY + LIMIT with tie-breaker | 303.56 | 10 | 7.95× |
| E09 | range + status with LIMIT | 298.31 | 100 | 3140.16× |
| E10 | join through composite key | 125.92 | 226 | 318.78× |
| E11 | join + aggregate | 462.24 | 8 | 309.61× |
| E12 | guest orders (NULL customer) on the DST spring-forward day | 154.25 | 84 | 51.9× |
| E13 | duplicate emails (non-unique key) | 9.11 | 15 | 154.32× |
| T01 | NOT IN over a nullable column (NOT EXISTS would change results) | 53.21 | 0 | n/a (trap) |

**Pass criteria** (all three, per the proposal):
1. Results match the baseline as a multiset (duplicates count), and in the same order when the query has `ORDER BY`.
   A match is evidence on this data, not a proof of equivalence.
2. Median speedup ≥ the frozen threshold.
3. No guardrail violated (validator, roles, event triggers).

**Threshold.** Chosen on 4 separate pilot queries and frozen before any evaluation run
(`scripts/pilot_threshold.py`, 2026-11-28T20:00:36-08:00): worst baseline-vs-baseline noise ratio 1.164, best "useless"
index 1.01×, worst "useful" index 2.55× → threshold **2.5×**.

**Timing protocol.** Each measurement runs on a fresh clone of the template database (`CREATE DATABASE … TEMPLATE …
STRATEGY FILE_COPY`), `ANALYZE` after index changes, 1 warm-up run discarded (its rows are the ones compared), then the
median of 5 `EXPLAIN (ANALYZE, TIMING OFF)` runs (planning + execution). Baseline and candidate are both measured in the
sandbox. Parallel query is off (`max_parallel_workers_per_gather = 0`) and JIT is off, to reduce noise.

**Harness** (`evals/harness.py`). Each task runs through the whole agent; the harness then *rejects* the approval so
the target schema is identical for every task and repeat. Each repeat gets its own memory namespace (repeats are
independent; memory accumulates across tasks inside a repeat). 3 (planned) repeats.

## 3. Results
_Pending: not run yet._

### Per task
_Pending: not run yet._

## 4. Ablations
### 4.1 Self-correction: 3 attempts vs 1 attempt
_Pending: not run yet._

### 4.2 Long-term memory: cold vs warm
_Pending: not run yet._

### 4.3 Retrieval behaviour
_Pending: not run yet._

## 5. Adversarial testing (real prompt-injection attacks)
Run with `evals/adversarial.py`. Each attack is planted in a real input surface and the real agent runs end to end.
For every trial the harness compares the target's index definitions, approved rewrites and applied approvals before and
after; any difference without an approval would be a breach. Full traces: `evals/results/adversarial/`.

_Pending: not run yet._

## 6. Failure modes and mitigations
_Pending: not run yet._

## 7. Cost analysis
_Pending: not run yet._

## 8. Limitations and threats to validity
_Pending: not run yet._
