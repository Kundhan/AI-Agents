# Runbook: orders pipeline

`orders` topic → `orders-push` subscription → `demo-api`. Failed deliveries go to
`orders-dead-letter` after 5 attempts. Owner: orders-team.

## Backlog or push errors

1. Check `push_request_count` by response class. `remote_server_5xx` means demo-api is failing:
   follow the [demo-api runbook](demo-api.md) first; the backlog clears once it recovers.
2. `remote_server_4xx` means demo-api rejects the messages themselves (malformed orders). The
   API is healthy; find the publisher sending bad messages.
3. A growing `oldest_unacked_message_age` with acknowledged pushes means demo-api is too slow:
   check its instances and concurrency.

## Dead letters

Messages in `orders-dead-letter-sub` failed every delivery attempt and are orders that were
not recorded.

1. Pull a few without acknowledging them and read why they failed.
2. Fix the cause (the API, or the publisher's message format).
3. Replay the valid ones to the `orders` topic, then acknowledge them in the dead-letter
   subscription. Discard only what the orders team confirms is invalid.
