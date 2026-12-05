# Runs on the Compute Engine VM (2026-11-29/30, cloud routing)

Exported read-only on 2026-12-05 from the VM (`/api/runs/{id}` + its `run_events` rows), before the `vm.sh reset-demo`
that the demo checklist runs before recording (it deletes the VM's run history). One file per run.

| Run | Query | Status | Attempts (speedup) |
|---|---|---|---|
| QP-1129-235605-710e | customers-email-prefix | awaiting_approval | failed 1.03×, failed 0.19×, passed 229.07× |
| QP-1130-001814-000c | customers-email-prefix | awaiting_approval | passed 6.44× |
| QP-1130-005713-7dd8 | customers-email-ci-prefix | rejected | passed 287.5× |
| **QP-1130-005846-af2b** | customers-email-ci-prefix | rejected | **failed 1.0× (speedup, plan_uses_change), passed 480.79×**: the self-correction run |
| QP-1130-010237-a664 | customers-email-ci-prefix | rejected | passed 552.28× |
| QP-1130-010505-ca4c / -010747-f303 / -010952-c940 | orders-customer-text-param | rejected | passed 13276.58× / 1734.59× / 3094.83× |
| QP-1130-011328-e85c / -011549-df07 / -011835-ed17 | orders-quarter-region-revenue | rejected | passed 5.74× / 5.51× / 5.23× |

The approvals were never applied (the two pending ones are still pending on the VM). On 2026-12-05 the VM was updated
to 9378e7d (`deploy/gce/push.sh`) and stopped again.
