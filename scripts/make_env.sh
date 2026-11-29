#!/usr/bin/env bash
# Creates .env from .env.example with random local passwords.
# Leaves NVIDIA_API_KEY / NIM_MODEL empty: paste your key into .env yourself (never into chat).
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -f .env ]]; then
  echo ".env already exists; not overwriting." >&2
  exit 1
fi
umask 077
rand() { openssl rand -hex 24; }
sed \
  -e "s/^TARGET_ADMIN_PASSWORD=.*/TARGET_ADMIN_PASSWORD=$(rand)/" \
  -e "s/^AGENT_RO_PASSWORD=.*/AGENT_RO_PASSWORD=$(rand)/" \
  -e "s/^EXECUTOR_PASSWORD=.*/EXECUTOR_PASSWORD=$(rand)/" \
  -e "s/^SANDBOX_ADMIN_PASSWORD=.*/SANDBOX_ADMIN_PASSWORD=$(rand)/" \
  -e "s/^SANDBOX_RUNNER_PASSWORD=.*/SANDBOX_RUNNER_PASSWORD=$(rand)/" \
  -e "s/^MEMORY_ADMIN_PASSWORD=.*/MEMORY_ADMIN_PASSWORD=$(rand)/" \
  -e "s/^MEMORY_APP_PASSWORD=.*/MEMORY_APP_PASSWORD=$(rand)/" \
  -e "s/^APPROVAL_SECRET=.*/APPROVAL_SECRET=$(openssl rand -hex 32)/" \
  .env.example > .env
echo "Wrote .env (mode 600). Add NVIDIA_API_KEY and NIM_MODEL by hand."
