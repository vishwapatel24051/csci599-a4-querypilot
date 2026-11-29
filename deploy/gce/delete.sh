#!/usr/bin/env bash
# Remove everything in the cloud (VM, disk, network, logs) by deleting the project. All charges stop.
# Irreversible after Google's 30-day recovery window. Run after grading.
#   deploy/gce/delete.sh --yes
source "$(dirname "$0")/common.sh"
[[ "${1:-}" == "--yes" ]] || { echo "This deletes project $PROJECT and everything in it. Re-run with --yes." >&2; exit 1; }
gcloud projects delete "$PROJECT" --quiet
