#!/usr/bin/env bash
# Shared settings for the scripts in this folder. Other scripts source this file.
# shellcheck disable=SC2034  # variables are used by the scripts that source this file

PROJECT_ID="${PROJECT_ID:-gcp-operations-agent}"
REGION="${REGION:-us-central1}"
APP_LABEL="app=autonomous-ops-agent"

# Demo estate
API_SERVICE="demo-api"
JOB_NAME="demo-job"
TOPIC="orders"
PUSH_SUB="orders-push"
DLQ_TOPIC="orders-dead-letter"
DLQ_SUB="orders-dead-letter-sub"
ZERO_RECORDS_METRIC="demo_job_zero_record_runs"
LOADGEN_JOB="load-gen"

# Private network: load-gen reaches the internal-only demo-api through it.
NETWORK="ops-demo"
SUBNET="ops-demo-$REGION"
SUBNET_RANGE="10.10.0.0/24"

# Service accounts (short names)
SA_API="demo-api"
SA_JOB="demo-job"
SA_LOADGEN="load-gen"
SA_PUSHER="pubsub-pusher"
SA_OPS_READER="ops-reader"
SA_OPS_ACTOR="ops-actor"

sa_email() { printf '%s@%s.iam.gserviceaccount.com' "$1" "$PROJECT_ID"; }

# Every gcloud call names the project explicitly, so the machine's default gcloud
# project is never used and never changed.
gc() { gcloud --project="$PROJECT_ID" --quiet "$@"; }

log() { printf '\n==> %s\n' "$*"; }

project_number() { gc projects describe "$PROJECT_ID" --format='value(projectNumber)'; }

pubsub_agent() { printf 'service-%s@gcp-sa-pubsub.iam.gserviceaccount.com' "$(project_number)"; }

api_url() { gc run services describe "$API_SERVICE" --region="$REGION" --format='value(status.url)'; }
