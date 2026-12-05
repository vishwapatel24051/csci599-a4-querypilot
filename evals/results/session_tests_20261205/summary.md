# Session tests, 2026-12-05 (2026-12-05 14:25:20 PST → 2026-12-05 14:41:35 PST, commit 793804d)

Real app, real databases, real models; one thing at a time. Script: `session_tests.py` (this folder); raw data: `results.json`, `app_*.json`, `harness/`, logs. The demo state was reset before and after; test queries removed.

## 1. Unsafe queries through the save-query API

| Case | HTTP | Refused | Reason |
|---|---|---|---|
| delete | 400 | yes | only SELECT is allowed (got DeleteStmt) |
| update-in-cte | 400 | yes | forbidden: UPDATE (data-modifying statement or CTE) |
| two-statements | 400 | yes | exactly one statement is allowed (got 2) |
| select-into | 400 | yes | forbidden: SELECT INTO (creates a table); unknown or non-application table: tmp_copy |
| for-update | 400 | yes | forbidden: FOR UPDATE/SHARE (takes row locks) |
| now | 400 | yes | function not on allowlist: now() |
| pg-sleep | 400 | yes | function not on allowlist: pg_sleep() |
| system-catalog | 400 | yes | schema not allowed: pg_catalog.pg_user |
| qp-schema | 400 | yes | schema not allowed: qp.approvals |
| limit-no-unique-order | 400 | yes | LIMIT/OFFSET requires the ORDER BY to include a unique key (add a unique tie-breaker such as id) |
| window-function | 400 | yes | function not on allowlist: row_number(); window functions are not supported: row_number() OVER |

Saved anyway: []

## 2. New saved queries through the app (hybrid routing, app defaults: 2 attempts, skip under 2 ms)

| Case | Result | Target before | Sandbox before → after | Speedup | Real DB after | LLM calls cloud / local | Tokens cloud / local | Memory hits | Time to result |
|---|---|---|---|---|---|---|---|---|---|
| already fast (unique index on sku) | already_fast | 0.02 ms | — | — | — | 0 / 0 | 0 / 0 | 0 | 3.1 s |
| new query, approved | applied | 83.83 ms | 103.312 → 0.038 ms | 2718.74× | 83.83 → 0.02 ms (4191.5×) | 1 / 4 | 5,713 / 6,321 | 0 | 85.4 s |
| same query again after the approval | already_fast | 0.02 ms | — | — | — | 0 / 0 | 0 / 0 | 0 | 3.1 s |
| aggregate over one week, rejected | rejected | 318.37 ms | 285.939 → 6.782 ms | 42.16× | — | 1 / 4 | 6,112 / 6,866 | 1 | 73.2 s |
| personal data (name): automatic local only | rejected | 7.07 ms | 7.431 → 0.032 ms | 232.22× | — | 0 / 5 | 0 / 9,605 | 0 | 51.9 s |
| 'Keep on this machine' ticked | rejected | 149.12 ms | 161.876 → 1.409 ms | 114.89× | — | 0 / 3 | 0 / 10,074 | 2 | 106.6 s |

## 3. Same tasks in three routing modes (harness protocol: 3 attempts, no skip, approval rejected)

| Mode | Task | Passed | Attempts | Sandbox before → after | Speedup | LLM calls cloud / local | Tokens cloud / local | Wall |
|---|---|---|---|---|---|---|---|---|
| local | E01 | yes | 1 | 106.451 → 0.078 ms | 1364.76× | 0 / 5 | 0 / 11,449 | 61.3 s |
| local | E09 | yes | 1 | 234.37 → 0.147 ms | 1594.35× | 0 / 5 | 0 / 12,520 | 63.4 s |
| local | E13 | yes | 1 | 7.807 → 0.066 ms | 118.29× | 0 / 3 | 0 / 9,242 | 107.9 s |
| hybrid | E01 | yes | 1 | 106.1 → 0.13 ms | 816.15× | 1 / 3 | 6,019 / 5,031 | 86.9 s |
| hybrid | E09 | yes | 1 | 233.443 → 0.072 ms | 3242.26× | 1 / 4 | 6,034 / 6,988 | 65.6 s |
| hybrid | E13 | yes | 1 | 8.432 → 0.05 ms | 168.64× | 0 / 5 | 0 / 10,110 | 54.0 s |
| cloud | E01 | yes | 1 | 114.522 → 0.079 ms | 1449.65× | 3 / 0 | 11,100 / 0 | 76.9 s |
| cloud | E09 | yes | 1 | 248.263 → 0.112 ms | 2216.63× | 3 / 0 | 10,662 / 0 | 66.7 s |
| cloud | E13 | yes | 1 | 7.341 → 0.086 ms | 85.36× | 3 / 0 | 8,250 / 0 | 46.5 s |

E01 = DATE(created_at) on orders, E09 = date range + status with LIMIT, E13 = customer by email (personal data). In cloud mode routing is off, so E13 goes to the cloud (as on the VM); in local and hybrid mode it never does.
