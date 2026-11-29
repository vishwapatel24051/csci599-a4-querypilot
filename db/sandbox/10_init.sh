#!/usr/bin/env bash
# Sandbox server: a template database with the same deterministic data as the target.
# Every sandbox trial clones a fresh database from this template (CREATE DATABASE ... TEMPLATE),
# so candidate indexes and rewrites never leak between trials and never touch the target.
set -euo pipefail

PSQL=(psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER")

echo "[sandbox] roles"
"${PSQL[@]}" --dbname postgres -v runner_pw="$SANDBOX_RUNNER_PASSWORD" <<'EOSQL'
CREATE ROLE sandbox_runner LOGIN PASSWORD :'runner_pw' CREATEDB NOSUPERUSER NOCREATEROLE NOINHERIT;
ALTER ROLE sandbox_runner SET statement_timeout = '120s';
ALTER ROLE sandbox_runner SET lock_timeout = '5s';
ALTER ROLE sandbox_runner SET idle_in_transaction_session_timeout = '60s';
CREATE DATABASE orders_template OWNER sandbox_runner;
ALTER DATABASE orders_template SET timezone = 'America/Los_Angeles';
EOSQL

echo "[sandbox] schema + seed into orders_template (as sandbox_runner)"
time "${PSQL[@]}" --dbname orders_template -c "SET ROLE sandbox_runner" \
     -f /qp/seed/01_schema.sql -f /qp/seed/02_data.sql

echo "[sandbox] guardrails"
"${PSQL[@]}" --dbname orders_template -f /qp/seed/03_guards.sql

"${PSQL[@]}" --dbname postgres -c "ALTER DATABASE orders_template WITH IS_TEMPLATE true"
echo "[sandbox] done"
