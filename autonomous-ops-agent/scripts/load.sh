#!/usr/bin/env bash
# Sends traffic to demo-api by running the load-gen Cloud Run job inside the project.
# demo-api accepts internal traffic only, so this never calls it from your machine.
#
#   ./scripts/load.sh [requests] [parallel]     defaults: 300 requests, 10 at a time
set -euo pipefail
cd "$(dirname "$0")"
# shellcheck source=config.sh
source ./config.sh

requests="${1:-300}"
parallel="${2:-10}"

log "Running $LOADGEN_JOB: $requests requests to $API_SERVICE, $parallel at a time"
gc run jobs execute "$LOADGEN_JOB" --region="$REGION" --wait \
  --update-env-vars="TARGET_URL=$(api_url),REQUESTS=$requests,PARALLEL=$parallel"
echo "Response counts are in the job's log ('load finished'):"
echo "  gcloud logging read 'resource.labels.job_name=\"$LOADGEN_JOB\" AND jsonPayload.message=\"load finished\"' --project=$PROJECT_ID --limit=1 --format='value(jsonPayload.responses)'"
