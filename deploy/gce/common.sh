# Shared settings for the deploy/gce scripts. The project id is read from QP_GCP_PROJECT or from
# deploy/gce/project.local (gitignored), so no personal project id is committed.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
PROJECT="${QP_GCP_PROJECT:-$(cat "$HERE/project.local" 2>/dev/null || true)}"
ZONE="${QP_GCP_ZONE:-us-central1-a}"
REGION="${ZONE%-*}"
VM="${QP_GCP_VM:-qp-vm}"
REMOTE_DIR="querypilot"
[[ -n "$PROJECT" ]] || { echo "Set QP_GCP_PROJECT or write the project id to deploy/gce/project.local" >&2; exit 1; }
G=(--project "$PROJECT" --zone "$ZONE")
vm_ssh() { gcloud compute ssh "$VM" "${G[@]}" --tunnel-through-iap --quiet "$@"; }
compose_cmd="docker compose -f docker-compose.yml -f deploy/gce/compose.gce.yml"
