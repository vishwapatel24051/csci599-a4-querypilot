#!/usr/bin/env bash
# Deploy (or redeploy) the committed code to the VM and start the stack.
#   deploy/gce/push.sh          # code only: the VM's .env and all Docker volumes (memory, approvals, data) are kept
#   deploy/gce/push.sh --env    # also copy the local .env (mode 600 on the VM) - first deploy or after a key change
# Ships `git archive HEAD` (tracked files only: no .env, no .venv, no .git) over the IAP tunnel.
source "$(dirname "$0")/common.sh"
cd "$ROOT"
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || echo "warning: uncommitted changes are NOT deployed (git archive HEAD)" >&2
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
git archive --format=tar.gz -o "$TMP/querypilot.tgz" HEAD
gcloud compute scp "$TMP/querypilot.tgz" "$VM:~/querypilot.tgz" "${G[@]}" --tunnel-through-iap --quiet
if [[ "${1:-}" == "--env" ]]; then
  gcloud compute scp "$ROOT/.env" "$VM:~/querypilot.env" "${G[@]}" --tunnel-through-iap --quiet
fi
vm_ssh --command "
set -e
mkdir -p ~/$REMOTE_DIR
tar -xzf ~/querypilot.tgz -C ~/$REMOTE_DIR && rm ~/querypilot.tgz
if [ -f ~/querypilot.env ]; then mv ~/querypilot.env ~/$REMOTE_DIR/.env; fi
chmod 600 ~/$REMOTE_DIR/.env
cd ~/$REMOTE_DIR && sudo $compose_cmd up -d --build
sudo $compose_cmd ps --format 'table {{.Service}}\t{{.State}}\t{{.Ports}}'"
echo "Deployed $(git rev-parse --short HEAD). Open the UI with: deploy/gce/tunnel.sh"
