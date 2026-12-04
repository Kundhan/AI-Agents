#!/usr/bin/env bash
# Switches every fault off and puts the demo estate back to its healthy settings.
# This is the manual reset for demos; the agent's own fixes arrive as draft pull requests.
set -euo pipefail
cd "$(dirname "$0")"
# shellcheck source=config.sh
source ./config.sh

log "demo-api: healthy settings"
gc run services update "$API_SERVICE" --region="$REGION" \
  --memory=256Mi --concurrency=10 --max-instances=2 \
  --update-env-vars=WORK_MS=50 \
  --remove-env-vars=FAULT_OOM_MB_PER_REQUEST,FAULT_PUSH_ERRORS

log "demo-job: healthy settings"
gc run jobs update "$JOB_NAME" --region="$REGION" --task-timeout=60s --max-retries=3 \
  --remove-env-vars=FAULT_ZERO_RECORDS,FAULT_SLOW_RATE,FAULT_SLOW_SECONDS

log "Dead-letter subscription: acknowledge everything waiting in it"
gc pubsub subscriptions seek "$DLQ_SUB" --time="$(date -u +%Y-%m-%dT%H:%M:%SZ)" >/dev/null

log "Done. Faults are off."
