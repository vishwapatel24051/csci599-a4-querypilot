#!/usr/bin/env bash
# Build the source-code ZIP for Brightspace from the committed code (git archive HEAD: tracked files only, so no .env,
# no .venv, no .git). The GitHub repo is private, so the ZIP is the copy TAs can open.
#   scripts/make_submission_zip.sh            # writes ~/Desktop/querypilot-submission.zip
set -euo pipefail
cd "$(dirname "$0")/.."
git ls-files --error-unmatch PROCESS_LOG.md >/dev/null 2>&1 \
  || { echo "PROCESS_LOG.md is not committed yet (the spec deducts 10 points without it)." >&2; exit 1; }
[[ -z "$(git status --porcelain --untracked-files=no)" ]] \
  || { echo "Uncommitted changes would not be in the ZIP: commit them first." >&2; exit 1; }
out="${1:-$HOME/Desktop/querypilot-submission.zip}"
git archive --format=zip --prefix=querypilot/ -o "$out" HEAD
if unzip -l "$out" | grep -qE '(^|/)\.env$'; then echo "A .env file is in the ZIP: stopping." >&2; rm -f "$out"; exit 1; fi
echo "Wrote $out ($(du -h "$out" | cut -f1), $(unzip -l "$out" | tail -1 | awk '{print $2}') files) from $(git rev-parse --short HEAD)"
