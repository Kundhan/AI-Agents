#!/usr/bin/env bash
# Switches on one fault in the demo estate. ./scripts/fix.sh switches every fault off.
set -euo pipefail
cd "$(dirname "$0")"
# shellcheck source=config.sh
source ./config.sh

usage() {
  cat <<'EOF'
Usage: ./scripts/break.sh <scenario>

  oom            demo-api keeps 8 MB per request until it runs out of memory.
                 Then send traffic: ./scripts/load.sh
  capacity       demo-api is limited to 1 instance handling 1 request at a time, and each
                 request takes 2 s. Then send traffic: ./scripts/load.sh
  zero-records   demo-job reads an empty source and still reports success. Runs the job.
  timeout        half of demo-job's task attempts stall past the task timeout; retries
                 hide most of it. Runs the job.
  push-errors    demo-api rejects Pub/Sub pushes, then 10 orders are published.
  poison         10 malformed orders are published; they end up in the dead-letter topic.
EOF
}

publish_orders() {
  local kind="$1" i message
  for i in $(seq 1 10); do
    if [[ "$kind" == valid ]]; then
      message="$(printf '{"order_id":"ord-%s-%02d","amount":%d}' "$(date +%s)" "$i" $((i * 7 + 3)))"
    else
      message="order #$i, amount: ???"
    fi
    gc pubsub topics publish "$TOPIC" --message="$message" >/dev/null
  done
  echo "  published 10 $kind orders to $TOPIC"
}

case "${1:-}" in
  oom)
    log "demo-api: memory leak on (256 MiB limit)"
    gc run services update "$API_SERVICE" --region="$REGION" \
      --update-env-vars=FAULT_OOM_MB_PER_REQUEST=8
    echo "Now run: ./scripts/load.sh"
    ;;
  capacity)
    log "demo-api: 1 instance x 1 request, 2 s per request"
    gc run services update "$API_SERVICE" --region="$REGION" \
      --max-instances=1 --concurrency=1 --update-env-vars=WORK_MS=2000
    echo "Now run: ./scripts/load.sh"
    ;;
  zero-records)
    log "demo-job: empty source"
    gc run jobs update "$JOB_NAME" --region="$REGION" --update-env-vars=FAULT_ZERO_RECORDS=1
    gc run jobs execute "$JOB_NAME" --region="$REGION" --async
    ;;
  timeout)
    log "demo-job: half of the attempts stall for 90 s against a 60 s task timeout"
    gc run jobs update "$JOB_NAME" --region="$REGION" \
      --update-env-vars=FAULT_SLOW_RATE=0.5,FAULT_SLOW_SECONDS=90
    gc run jobs execute "$JOB_NAME" --region="$REGION" --async
    ;;
  push-errors)
    log "demo-api: Pub/Sub push handler returns 500"
    gc run services update "$API_SERVICE" --region="$REGION" --update-env-vars=FAULT_PUSH_ERRORS=1
    publish_orders valid
    ;;
  poison)
    log "Publishing malformed orders"
    publish_orders malformed
    ;;
  -h | --help | "")
    usage
    ;;
  *)
    echo "Unknown scenario: $1" >&2
    usage >&2
    exit 2
    ;;
esac
