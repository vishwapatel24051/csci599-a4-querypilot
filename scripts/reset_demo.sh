#!/usr/bin/env bash
# Reset the DEMO state between rehearsals (NOT used by the evaluation, which never applies changes).
#   - drops QueryPilot (qp_*) indexes from the target and from the sandbox template
#   - removes approved-rewrite saved-query versions, approvals and approval attempts
#   - clears demo-namespace memory ('app'): runs, events, LLM usage, tuning outcomes, checkpoints
# Evaluation/adversarial namespaces (eval-*, adv-*) and their result files are kept.
# Usage: scripts/reset_demo.sh --yes
set -euo pipefail
cd "$(dirname "$0")/.."
[[ "${1:-}" == "--yes" ]] || { echo "This deletes demo state. Re-run with --yes." >&2; exit 1; }

docker compose exec -T target psql -v ON_ERROR_STOP=1 -U qp_admin -d orders_demo -q <<'EOSQL'
DO $$ DECLARE r record; BEGIN
  FOR r IN SELECT indexname FROM pg_indexes WHERE schemaname = 'public' AND indexname LIKE 'qp\_%' LOOP
    EXECUTE format('DROP INDEX public.%I', r.indexname);
  END LOOP;
END $$;
DELETE FROM qp.saved_queries WHERE source = 'approved_rewrite';
UPDATE qp.saved_queries SET approval_id = NULL;
DELETE FROM qp.approval_attempts;
DELETE FROM qp.approvals;
COMMENT ON TABLE orders IS NULL;
COMMENT ON TABLE customers IS NULL;
ANALYZE orders;
ANALYZE customers;
EOSQL

docker compose exec -T sandbox psql -v ON_ERROR_STOP=1 -U sbx_admin -d orders_template -q <<'EOSQL'
DO $$ DECLARE r record; BEGIN
  FOR r IN SELECT indexname FROM pg_indexes WHERE schemaname = 'public' AND indexname LIKE 'qp\_%' LOOP
    EXECUTE format('DROP INDEX public.%I', r.indexname);
  END LOOP;
END $$;
EOSQL

docker compose exec -T memory psql -v ON_ERROR_STOP=1 -U mem_admin -d qp_memory -q <<'EOSQL'
CREATE TEMP TABLE demo_runs AS SELECT run_id FROM runs WHERE coalesce(config->>'namespace', 'app') = 'app';
DELETE FROM run_events WHERE run_id IN (SELECT run_id FROM demo_runs);
DELETE FROM llm_usage WHERE run_id IN (SELECT run_id FROM demo_runs);
DELETE FROM checkpoint_writes WHERE thread_id IN (SELECT run_id FROM demo_runs);
DELETE FROM checkpoint_blobs WHERE thread_id IN (SELECT run_id FROM demo_runs);
DELETE FROM checkpoints WHERE thread_id IN (SELECT run_id FROM demo_runs);
DELETE FROM runs WHERE run_id IN (SELECT run_id FROM demo_runs);
DELETE FROM tuning_outcomes WHERE namespace = 'app';
DELETE FROM docs_chunks WHERE page = 'zz-performance-tips';
EOSQL
echo "Demo state reset."
