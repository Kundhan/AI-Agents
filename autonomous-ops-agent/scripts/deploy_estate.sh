#!/usr/bin/env bash
# Builds and deploys the demo estate: the demo-api Cloud Run service, the demo-job Cloud Run
# job, the orders Pub/Sub topic with a push subscription and dead-letter topic, and a
# log-based metric. Running it again redeploys everything in its healthy (no fault) state.
#
#   ./scripts/deploy_estate.sh
set -euo pipefail
cd "$(dirname "$0")"
# shellcheck source=config.sh
source ./config.sh
ESTATE="../demo_estate"

log "Deploying $API_SERVICE (Cloud Build builds the image; no local Docker needed)"
# Internal ingress: requests from the internet are refused before they reach the service.
# Only Pub/Sub push in this project and load-gen over the private network can call it,
# and both must also sign in as an identity holding roles/run.invoker.
gc run deploy "$API_SERVICE" --source="$ESTATE/api" --region="$REGION" \
  --service-account="$(sa_email "$SA_API")" --no-allow-unauthenticated --ingress=internal \
  --memory=256Mi --cpu=1 --concurrency=10 --min-instances=0 --max-instances=2 \
  --timeout=30s --labels="$APP_LABEL" --set-env-vars=WORK_MS=50
url="$(api_url)"
for sa in "$SA_PUSHER" "$SA_LOADGEN"; do
  gc run services add-iam-policy-binding "$API_SERVICE" --region="$REGION" \
    --member="serviceAccount:$(sa_email "$sa")" --role=roles/run.invoker >/dev/null
done

log "Deploying $JOB_NAME"
gc run jobs deploy "$JOB_NAME" --source="$ESTATE/job" --region="$REGION" \
  --service-account="$(sa_email "$SA_JOB")" --tasks=1 --max-retries=3 --task-timeout=60s \
  --memory=512Mi --cpu=1 --labels="$APP_LABEL" --set-env-vars=RECORDS=100

log "Deploying $LOADGEN_JOB (all its traffic goes through the private network)"
gc run jobs deploy "$LOADGEN_JOB" --source="$ESTATE/loadgen" --region="$REGION" \
  --service-account="$(sa_email "$SA_LOADGEN")" --tasks=1 --max-retries=0 --task-timeout=600s \
  --memory=512Mi --cpu=1 --labels="$APP_LABEL" \
  --network="$NETWORK" --subnet="$SUBNET" --vpc-egress=all-traffic

log "Pub/Sub: $TOPIC -> $PUSH_SUB -> $API_SERVICE, dead letters to $DLQ_TOPIC"
for topic in "$TOPIC" "$DLQ_TOPIC"; do
  gc pubsub topics describe "$topic" >/dev/null 2>&1 \
    || gc pubsub topics create "$topic" --labels="$APP_LABEL"
done
gc pubsub subscriptions describe "$DLQ_SUB" >/dev/null 2>&1 \
  || gc pubsub subscriptions create "$DLQ_SUB" --topic="$DLQ_TOPIC" \
    --message-retention-duration=1d --labels="$APP_LABEL"

push_settings=(
  --push-endpoint="$url/pubsub/push"
  --push-auth-service-account="$(sa_email "$SA_PUSHER")"
  --ack-deadline=10
  --dead-letter-topic="$DLQ_TOPIC"
  --max-delivery-attempts=5
  --min-retry-delay=10s
  --max-retry-delay=60s
)
if gc pubsub subscriptions describe "$PUSH_SUB" >/dev/null 2>&1; then
  gc pubsub subscriptions update "$PUSH_SUB" "${push_settings[@]}"
else
  gc pubsub subscriptions create "$PUSH_SUB" --topic="$TOPIC" --labels="$APP_LABEL" \
    "${push_settings[@]}"
fi

# Pub/Sub's own service agent moves undeliverable messages, so it needs these two grants.
agent="serviceAccount:$(pubsub_agent)"
gc pubsub topics add-iam-policy-binding "$DLQ_TOPIC" \
  --member="$agent" --role=roles/pubsub.publisher >/dev/null
gc pubsub subscriptions add-iam-policy-binding "$PUSH_SUB" \
  --member="$agent" --role=roles/pubsub.subscriber >/dev/null

log "Log-based metric $ZERO_RECORDS_METRIC (job runs that processed nothing)"
filter='resource.type="cloud_run_job" AND resource.labels.job_name="'"$JOB_NAME"'"'
filter+=' AND jsonPayload.event="job_summary" AND jsonPayload.records_processed=0'
if gc logging metrics describe "$ZERO_RECORDS_METRIC" >/dev/null 2>&1; then
  gc logging metrics update "$ZERO_RECORDS_METRIC" --log-filter="$filter"
else
  gc logging metrics create "$ZERO_RECORDS_METRIC" --log-filter="$filter" \
    --description="demo-job runs that reported success but processed zero records"
fi

log "Done. $API_SERVICE is internal-only at $url"
echo "Try a fault:   ./scripts/break.sh --help"
