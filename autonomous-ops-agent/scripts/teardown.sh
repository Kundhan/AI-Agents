#!/usr/bin/env bash
# Deletes everything billable in the demo estate. The project, its APIs, the budget alert and
# Firestore (free at this size) stay, so ./scripts/deploy_estate.sh can bring it all back.
#
#   ./scripts/teardown.sh --yes          delete the demo estate
#   ./scripts/teardown.sh --yes --all    also delete the service accounts and private network
set -euo pipefail
cd "$(dirname "$0")"
# shellcheck source=config.sh
source ./config.sh

confirmed=false
everything=false
for arg in "$@"; do
  case "$arg" in
    --yes) confirmed=true ;;
    --all) everything=true ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done
if [[ "$confirmed" != true ]]; then
  echo "This deletes the demo estate in $PROJECT_ID. Run again with --yes to go ahead."
  exit 1
fi

remove() {
  local what="$1"; shift
  if "$@" >/dev/null 2>&1; then echo "  deleted $what"; else echo "  $what: not found"; fi
}

log "Deleting the demo estate in $PROJECT_ID"
remove "Pub/Sub subscription $PUSH_SUB" gc pubsub subscriptions delete "$PUSH_SUB"
remove "Pub/Sub subscription $DLQ_SUB" gc pubsub subscriptions delete "$DLQ_SUB"
remove "Pub/Sub topic $TOPIC" gc pubsub topics delete "$TOPIC"
remove "Pub/Sub topic $DLQ_TOPIC" gc pubsub topics delete "$DLQ_TOPIC"
remove "Cloud Run service $API_SERVICE" gc run services delete "$API_SERVICE" --region="$REGION"
remove "Cloud Run job $JOB_NAME" gc run jobs delete "$JOB_NAME" --region="$REGION"
remove "Cloud Run job $LOADGEN_JOB" gc run jobs delete "$LOADGEN_JOB" --region="$REGION"
remove "log metric $ZERO_RECORDS_METRIC" gc logging metrics delete "$ZERO_RECORDS_METRIC"
remove "container images (cloud-run-source-deploy)" \
  gc artifacts repositories delete cloud-run-source-deploy --location="$REGION"

if [[ "$everything" == true ]]; then
  log "Deleting service accounts and the private network"
  for sa in "$SA_API" "$SA_JOB" "$SA_LOADGEN" "$SA_PUSHER" "$SA_OPS_READER" "$SA_OPS_ACTOR"; do
    remove "service account $sa" gc iam service-accounts delete "$(sa_email "$sa")"
  done
  remove "subnet $SUBNET" gc compute networks subnets delete "$SUBNET" --region="$REGION"
  remove "network $NETWORK" gc compute networks delete "$NETWORK"
fi

log "Done. Nothing billable from the demo estate is left running."
