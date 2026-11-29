#!/usr/bin/env bash
# Target database (orders_demo): roles, seed data, approval + saved-query tables, guardrails.
# Runs once, on first start of an empty volume (docker-entrypoint-initdb.d).
set -euo pipefail

PSQL=(psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB")

echo "[target] roles"
"${PSQL[@]}" -v agent_ro_pw="$AGENT_RO_PASSWORD" -v executor_pw="$EXECUTOR_PASSWORD" <<'EOSQL'
-- agent_ro: what the agent's tools use. SELECT only, read-only transactions, short timeouts.
CREATE ROLE agent_ro LOGIN PASSWORD :'agent_ro_pw' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
ALTER ROLE agent_ro SET default_transaction_read_only = on;
ALTER ROLE agent_ro SET statement_timeout = '60s';
ALTER ROLE agent_ro SET lock_timeout = '2s';
ALTER ROLE agent_ro SET idle_in_transaction_session_timeout = '60s';

-- executor: the only role that can change the target (CREATE INDEX, approvals, saved-query versions).
CREATE ROLE executor LOGIN PASSWORD :'executor_pw' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
ALTER ROLE executor SET statement_timeout = '300s';
ALTER ROLE executor SET lock_timeout = '5s';
ALTER ROLE executor SET idle_in_transaction_session_timeout = '60s';

ALTER DATABASE orders_demo SET timezone = 'America/Los_Angeles';
REVOKE ALL ON DATABASE orders_demo FROM PUBLIC;
GRANT CONNECT ON DATABASE orders_demo TO agent_ro, executor;
GRANT USAGE, CREATE ON SCHEMA public TO executor;
GRANT USAGE ON SCHEMA public TO agent_ro;
EOSQL

echo "[target] schema + seed (as executor, so executor owns the tables and can CREATE INDEX)"
time "${PSQL[@]}" -c "SET ROLE executor" -f /qp/seed/01_schema.sql -f /qp/seed/02_data.sql

echo "[target] approvals + saved queries"
"${PSQL[@]}" -c "CREATE SCHEMA qp AUTHORIZATION executor"
"${PSQL[@]}" -c "SET ROLE executor" -f /qp/target/qp_schema.sql

echo "[target] grants"
"${PSQL[@]}" <<'EOSQL'
GRANT SELECT ON customers, products, orders, order_items TO agent_ro;
-- executor keeps CREATE on public: Postgres requires it for CREATE INDEX. The qp_guard_ddl event trigger
-- blocks every other DDL command for executor (CREATE TABLE, DROP, ALTER, ...).
EOSQL

echo "[target] guardrails"
"${PSQL[@]}" -f /qp/seed/03_guards.sql
echo "[target] done"
