#!/usr/bin/env bash
# Open the cloud UI on this laptop at http://127.0.0.1:8080 through an IAP SSH tunnel (Ctrl+C to close).
# Nothing on the VM listens publicly: the app is bound to the VM's 127.0.0.1:8000 and the only firewall rule
# allows SSH from Google's IAP range. Port 8080 locally keeps it apart from the laptop deployment on 8000.
source "$(dirname "$0")/common.sh"
LOCAL_PORT="${1:-8080}"
echo "Cloud UI: http://127.0.0.1:$LOCAL_PORT  (Ctrl+C to close the tunnel)"
vm_ssh -- -N -L "$LOCAL_PORT:127.0.0.1:8000"
