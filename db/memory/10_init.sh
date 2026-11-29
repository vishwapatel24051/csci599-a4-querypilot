#!/usr/bin/env bash
# Memory server: tuning history, run traces, LLM usage, docs snapshot chunks and LangGraph checkpoints.
# Lives on its own named volume so it survives `docker compose down` / `up` and app redeploys.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres -v app_pw="$MEMORY_APP_PASSWORD" <<'EOSQL'
CREATE ROLE memory_app LOGIN PASSWORD :'app_pw' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
ALTER ROLE memory_app SET statement_timeout = '30s';
ALTER ROLE memory_app SET lock_timeout = '5s';
ALTER ROLE memory_app SET idle_in_transaction_session_timeout = '120s';
ALTER DATABASE qp_memory OWNER TO memory_app;
EOSQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname qp_memory <<'EOSQL'
ALTER SCHEMA public OWNER TO memory_app;
EOSQL
echo "[memory] done (tables are created by the app's migrations)"
