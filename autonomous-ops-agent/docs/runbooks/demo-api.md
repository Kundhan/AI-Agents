# Runbook: demo-api

Order API on Cloud Run. Owner: orders-team. User-facing: an outage means orders are not recorded.

## 5xx errors

1. Check the system log (`run.googleapis.com/varlog/system`) for `Memory limit ... exceeded`.
   If present, instances are being restarted and their in-flight requests fail: raise the
   memory limit (e.g. 256Mi to 512Mi) and look for what grew.
2. Otherwise read the request log for the failing paths and the latest revision's errors.
   If the errors started with a new revision, roll traffic back to the previous one.

## 429s and slow responses

The service is at its maximum instance count, so requests queue and are turned away. Compare
active instances with `max_instances`; raise the maximum or the concurrency, or reduce load.
`load-gen` is demo traffic and can be stopped.

## Downstream effects

`orders-push` delivers to this service. While it returns errors, push deliveries fail and
orders move to `orders-dead-letter-sub`; replay them once the service is healthy (see
[orders-pipeline](orders-pipeline.md#dead-letters)).
