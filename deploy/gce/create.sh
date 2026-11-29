#!/usr/bin/env bash
# One-time infrastructure for QueryPilot on Google Compute Engine. BILLABLE: run only after approving the cost.
#   QP_GCP_PROJECT=<new-project-id> deploy/gce/create.sh <billing-account-id>
# Creates: project (linked to the billing account), Compute/IAP/Logging APIs, a custom VPC with ONE inbound rule
# (SSH from Google's IAP range only; the default network and its 0.0.0.0/0 rules are deleted), and one
# e2-standard-2 Ubuntu 24.04 VM (30 GB pd-balanced, Shielded VM, OS Login, logging/monitoring scopes only) that
# stops itself after 12 hours of running. Then installs Docker Engine + Compose from Docker's apt repository.
# Estimated cost (us-central1): ~$0.067/h VM + ~$0.70/week disk + ~$0.005/h external IP => ~$12.80/week if left
# running; ~$0.70/week while stopped. Delete the project after grading (deploy/gce/delete.sh).
source "$(dirname "$0")/common.sh"
BILLING="${1:?usage: create.sh <billing-account-id>}"

gcloud projects create "$PROJECT" --name="CSCI599 A4 QueryPilot" --labels=course=csci599,app=querypilot
gcloud billing projects link "$PROJECT" --billing-account="$BILLING"
gcloud services enable compute.googleapis.com iap.googleapis.com logging.googleapis.com --project "$PROJECT"

gcloud compute networks create qp-net --project "$PROJECT" --subnet-mode=custom
gcloud compute networks subnets create qp-subnet --project "$PROJECT" --network=qp-net --region="$REGION" --range=10.20.0.0/24
gcloud compute firewall-rules create qp-allow-ssh-from-iap --project "$PROJECT" --network=qp-net --direction=INGRESS \
  --action=allow --rules=tcp:22 --source-ranges=35.235.240.0/20 \
  --description="SSH only through Identity-Aware Proxy TCP forwarding; no other inbound traffic"
for r in default-allow-icmp default-allow-internal default-allow-rdp default-allow-ssh; do
  gcloud compute firewall-rules delete "$r" --project "$PROJECT" --quiet || true
done
gcloud compute networks delete default --project "$PROJECT" --quiet || true

gcloud compute instances create "$VM" "${G[@]}" --machine-type e2-standard-2 \
  --image-family ubuntu-2404-lts-amd64 --image-project ubuntu-os-cloud \
  --boot-disk-size 30GB --boot-disk-type pd-balanced --network qp-net --subnet qp-subnet \
  --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring \
  --labels app=querypilot,course=csci599 --metadata enable-oslogin=TRUE \
  --scopes=https://www.googleapis.com/auth/logging.write,https://www.googleapis.com/auth/monitoring.write \
  --max-run-duration=12h --instance-termination-action=STOP

sleep 30
vm_ssh --command '
set -e
sudo apt-get update -qq
sudo apt-get install -y -qq ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker "$USER"'
echo "Infrastructure ready. Next: deploy/gce/push.sh --env"
