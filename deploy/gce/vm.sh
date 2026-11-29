#!/usr/bin/env bash
# Day-to-day control of the cloud VM.
#   deploy/gce/vm.sh start        # start the VM (Docker restarts the stack; it stops itself after 12 h)
#   deploy/gce/vm.sh stop         # stop the VM: compute billing stops, only the disk is billed (~$0.70/week)
#   deploy/gce/vm.sh status       # VM state + container states
#   deploy/gce/vm.sh ps|logs      # docker compose ps / last 100 log lines of the app
#   deploy/gce/vm.sh reset-demo   # scripts/reset_demo.sh --yes on the VM (before recording)
#   deploy/gce/vm.sh ssh          # interactive shell on the VM
source "$(dirname "$0")/common.sh"
case "${1:-status}" in
  start) gcloud compute instances start "$VM" "${G[@]}" ;;
  stop) gcloud compute instances stop "$VM" "${G[@]}" ;;
  status)
    gcloud compute instances describe "$VM" "${G[@]}" --format="value(name,status,machineType.basename())"
    if [[ "$(gcloud compute instances describe "$VM" "${G[@]}" --format='value(status)')" == RUNNING ]]; then
      vm_ssh --command "cd ~/$REMOTE_DIR && sudo $compose_cmd ps --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'"
    fi ;;
  ps) vm_ssh --command "cd ~/$REMOTE_DIR && sudo $compose_cmd ps" ;;
  logs) vm_ssh --command "cd ~/$REMOTE_DIR && sudo $compose_cmd logs --tail 100 app" ;;
  reset-demo) vm_ssh --command "cd ~/$REMOTE_DIR && sudo scripts/reset_demo.sh --yes" ;;
  ssh) vm_ssh ;;
  *) echo "usage: vm.sh start|stop|status|ps|logs|reset-demo|ssh" >&2; exit 1 ;;
esac
