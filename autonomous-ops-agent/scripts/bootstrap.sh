#!/usr/bin/env bash
# One-time setup of the Google Cloud project: APIs, service accounts, IAM, Firestore and a
# monthly budget alert. Safe to run again; it only creates what is missing.
#
#   ./scripts/bootstrap.sh
#   PROJECT_ID=my-project BUDGET_AMOUNT=30USD ./scripts/bootstrap.sh
set -euo pipefail
cd "$(dirname "$0")"
# shellcheck source=config.sh
source ./config.sh

BUDGET_NAME="autonomous-ops-agent-monthly"
BUDGET_AMOUNT="${BUDGET_AMOUNT:-50USD}"

log "Project $PROJECT_ID, region $REGION"
gc projects describe "$PROJECT_ID" --format='value(projectId)' >/dev/null

log "Enabling APIs (the first run takes a minute or two)"
gc services enable \
  run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  compute.googleapis.com pubsub.googleapis.com monitoring.googleapis.com \
  logging.googleapis.com cloudasset.googleapis.com firestore.googleapis.com \
  secretmanager.googleapis.com aiplatform.googleapis.com iam.googleapis.com \
  iamcredentials.googleapis.com cloudresourcemanager.googleapis.com \
  cloudbilling.googleapis.com billingbudgets.googleapis.com

ensure_sa() {
  local name="$1" display="$2"
  if gc iam service-accounts describe "$(sa_email "$name")" >/dev/null 2>&1; then
    echo "  $name: exists"
  else
    gc iam service-accounts create "$name" --display-name="$display"
  fi
}

grant_project_role() {
  gc projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:$1" --role="$2" --condition=None >/dev/null
  echo "  $2 -> $1"
}

log "Service accounts"
ensure_sa "$SA_API" "demo-api runtime"
ensure_sa "$SA_JOB" "demo-job runtime"
ensure_sa "$SA_LOADGEN" "load-gen runtime (calls demo-api from inside the project)"
ensure_sa "$SA_PUSHER" "Pub/Sub push identity for demo-api"
ensure_sa "$SA_OPS_READER" "Ops agent: read-only telemetry"
ensure_sa "$SA_OPS_ACTOR" "Ops agent: approved changes only"

log "IAM (least privilege)"
grant_project_role "$(sa_email "$SA_API")" roles/logging.logWriter
grant_project_role "$(sa_email "$SA_JOB")" roles/logging.logWriter
grant_project_role "$(sa_email "$SA_LOADGEN")" roles/logging.logWriter
for role in roles/monitoring.viewer roles/logging.viewer roles/cloudasset.viewer \
  roles/run.viewer roles/pubsub.viewer roles/datastore.viewer; do
  grant_project_role "$(sa_email "$SA_OPS_READER")" "$role"
done
grant_project_role "$(sa_email "$SA_OPS_ACTOR")" roles/run.developer
# Approved alert fixes: create policies, switch them on or off, add notification channels.
grant_project_role "$(sa_email "$SA_OPS_ACTOR")" roles/monitoring.alertPolicyEditor
# The actor deploys new revisions that run as the demo identities, so it needs actAs on them only.
for sa in "$SA_API" "$SA_JOB"; do
  gc iam service-accounts add-iam-policy-binding "$(sa_email "$sa")" \
    --member="serviceAccount:$(sa_email "$SA_OPS_ACTOR")" \
    --role=roles/iam.serviceAccountUser >/dev/null
  echo "  roles/iam.serviceAccountUser on $sa -> $SA_OPS_ACTOR"
done
# The operator running the agent makes approved live changes as ops-actor, through short-lived
# impersonation (no keys). Only this signed-in operator may mint its tokens.
operator="$(gcloud config get-value account 2>/dev/null)"
if [[ -n "$operator" ]]; then
  gc iam service-accounts add-iam-policy-binding "$(sa_email "$SA_OPS_ACTOR")" \
    --member="user:$operator" --role=roles/iam.serviceAccountTokenCreator >/dev/null
  echo "  roles/iam.serviceAccountTokenCreator on $SA_OPS_ACTOR -> the signed-in operator"
fi

log "Source deploys: Cloud Build runs as the Compute default service account"
grant_project_role "$(project_number)-compute@developer.gserviceaccount.com" roles/run.builder

log "Pub/Sub service agent may mint tokens for the push identity"
gcloud beta services identity create --service=pubsub.googleapis.com \
  --project="$PROJECT_ID" --quiet >/dev/null
gc iam service-accounts add-iam-policy-binding "$(sa_email "$SA_PUSHER")" \
  --member="serviceAccount:$(pubsub_agent)" \
  --role=roles/iam.serviceAccountTokenCreator >/dev/null
echo "  roles/iam.serviceAccountTokenCreator on $SA_PUSHER -> Pub/Sub service agent"

log "Private network $NETWORK (no public IPs, no inbound firewall rules)"
if gc compute networks describe "$NETWORK" >/dev/null 2>&1; then
  echo "  $NETWORK: exists"
else
  gc compute networks create "$NETWORK" --subnet-mode=custom
fi
if gc compute networks subnets describe "$SUBNET" --region="$REGION" >/dev/null 2>&1; then
  echo "  $SUBNET: exists"
else
  # Private Google Access lets jobs on this subnet reach Google APIs and internal-only
  # Cloud Run services without leaving Google's network.
  gc compute networks subnets create "$SUBNET" --network="$NETWORK" --region="$REGION" \
    --range="$SUBNET_RANGE" --enable-private-ip-google-access
fi

log "Firestore (native mode) for the knowledge base"
if gc firestore databases describe --database='(default)' >/dev/null 2>&1; then
  echo "  (default) database: exists"
else
  gc firestore databases create --location="$REGION" --type=firestore-native
fi

log "Monthly budget alert ($BUDGET_AMOUNT; emails billing admins at 50%, 90% and 100%)"
billing_account="$(gc billing projects describe "$PROJECT_ID" --format='value(billingAccountName)')"
billing_account="${billing_account#billingAccounts/}"
if [[ -z "$billing_account" ]]; then
  echo "No billing account is linked to $PROJECT_ID. Link one in the console, then run this again." >&2
  exit 1
fi
existing="$(gcloud billing budgets list --billing-account="$billing_account" \
  --billing-project="$PROJECT_ID" --filter="displayName=$BUDGET_NAME" --format='value(name)')"
if [[ -n "$existing" ]]; then
  echo "  $BUDGET_NAME: exists"
else
  gcloud billing budgets create --billing-account="$billing_account" \
    --billing-project="$PROJECT_ID" --display-name="$BUDGET_NAME" \
    --budget-amount="$BUDGET_AMOUNT" --filter-projects="projects/$PROJECT_ID" \
    --threshold-rule=percent=0.5 --threshold-rule=percent=0.9 --threshold-rule=percent=1.0
fi

log "Done. Next: ./scripts/deploy_estate.sh"
