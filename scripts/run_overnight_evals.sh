#!/usr/bin/env bash
# Runs the full evaluation unattended (several hours), then rebuilds the report.
#   main:               13 tasks + 1 trap, 3 repeats, max 3 attempts (the system as designed)
#   ablation-1attempt:  same, max 1 attempt (no self-correction)
#   memory:             DATE() tasks, cold pass then warm pass in the same memory namespace, 3 repeats
# Logs: evals/results/logs/. Results: evals/results/harness/. Never applies changes to the target.
set -u
cd "$(dirname "$0")/.."
LOG=evals/results/logs
mkdir -p "$LOG"
run() {
  local label=$1; shift
  echo "=== $(date '+%F %T') start $label $*"
  PYTHONPATH=app .venv/bin/python -u evals/harness.py --label "$label" "$@" > "$LOG/harness_${label}_$(date +%Y%m%d-%H%M).log" 2>&1
  echo "=== $(date '+%F %T') end $label exit=$?"
}
run main --repeats 3
run ablation-1attempt --repeats 3 --max-attempts 1
run memory --repeats 3 --tasks E02,E03,E12 --warm
.venv/bin/python scripts/make_report.py
echo "=== $(date '+%F %T') all evaluations finished"
