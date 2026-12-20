# 4. Webhooks go through a transactional outbox

## Context

A merchant wants to hear when an invoice reaches its final answer. Sending the webhook directly from the code that records the answer has two bad cases: the app crashes between saving the status and sending (the merchant is never told), or the webhook is sent and then the transaction rolls back (the merchant is told something that is not true).

## Decision

When an invoice's status becomes `reported`, `rejected`, `blocked` or `review`, one `WebhookDelivery` row per active endpoint is created in the same transaction as the status, with the JSON payload frozen at that moment. Sending happens afterwards in a Celery task. A delivery is reserved for 5 minutes by a single `UPDATE` that only one worker can win, so two workers do not send the same message at once. Failed deliveries are retried by Celery beat (every minute) after 1, 2, 4, 8 ... minutes, 8 attempts in all. Messages are signed with HMAC-SHA256 over `"<timestamp>.<body>"`.

## Consequences

- Delivery is at least once. A message can arrive twice (for example when the merchant answers after the 10 s timeout), so the message carries a delivery id and the receiver is expected to ignore repeats.
- If the queue is down, deliveries stay `pending` in the database and the sweep finds them.
- An error in the webhook code cannot stop an invoice status from being saved (savepoint plus catch-all).
- Message order is not guaranteed across retries.
