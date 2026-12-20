# Demo script

About 10 minutes. It shows the parts that are hard to get right: the chain, idempotency, retries, and webhooks. Every output below was seen in a real run against the ZATCA sandbox, except the failure steps in section 5, which are described rather than shown. Use the [quick start](../README.md#quick-start) first, so you have the stack running and a key in `KEY`.

## 1. Issue an invoice

```bash
curl -s -X POST http://127.0.0.1:8000/v1/invoices \
  -H "Authorization: Bearer $KEY" -H "Idempotency-Key: demo-1" -H "Content-Type: application/json" \
  -d '{"type":"simplified","number":"DEMO-1","items":[{"name":"Consulting","quantity":2,"unit_price":50}]}'
```

The response is `201` with `"status":"pending"`, a counter, a hash, `previous_hash` and a QR code. The invoice is signed and stored. Reporting happens next, outside the request.

## 2. See it reported

```bash
sleep 3
curl -s "http://127.0.0.1:8000/v1/invoices?limit=1" -H "Authorization: Bearer $KEY"
```

`status` is now `reported`, `attempts` is `1`, `last_http_status` is `200`. In the worker's log (`docker compose --env-file .env -f deploy/compose.yml logs worker`) you can see the task arrive and finish in about a second. That path ran through Redis and a separate container, not inside the web request.

## 3. Repeat the request (idempotency)

Run the exact command from step 1 again, with `-i` to see the headers.

You get `HTTP 200` and `Idempotent-Replayed: true`, and the same counter. No second invoice exists. Now change the price and keep the key:

```bash
curl -s -X POST http://127.0.0.1:8000/v1/invoices \
  -H "Authorization: Bearer $KEY" -H "Idempotency-Key: demo-1" -H "Content-Type: application/json" \
  -d '{"type":"simplified","number":"DEMO-1","items":[{"name":"Consulting","quantity":2,"unit_price":60}]}'
```

`409` with `idempotency_key_reused`. A client cannot change an invoice by retrying it.

## 4. Show the chain

Issue two more invoices (new keys and numbers), then list them:

```bash
curl -s "http://127.0.0.1:8000/v1/invoices?limit=3" -H "Authorization: Bearer $KEY" \
  | python3 -c "import sys,json; [print(r['counter'], r['status'], r['hash'][:12], r['previous_hash'][:12]) for r in json.load(sys.stdin)['results']]"
```

Each row's previous hash is the hash of the row below it. The first invoice of a unit links to ZATCA's fixed initial hash. The ZATCA sandbox would have accepted a broken chain ([spike findings](spike-findings.md)), so this is the gateway's own guarantee.

## 5. Failures (explain, or try them with the fake adapter in the tests)

- **Worker dies after sending:** the invoice stays `pending`. Celery beat's sweep queues it again within 5 minutes and the same signed invoice is sent. `python manage.py sweep_pending` does it by hand.
- **ZATCA says no (400):** the invoice becomes `rejected`, stays in the chain, and is never sent again. See `test_rejected_invoice_keeps_its_place_and_the_next_one_chains_from_it`.
- **ZATCA does not answer:** `retrying`, then the same invoice is resent after 30 s, 1 min, 2 min and so on. See `test_retry_sends_the_identical_invoice_again`.
- **Parallel requests:** `test_parallel_requests_never_share_a_counter_and_the_chain_stays_intact` runs 8 threads of 6 invoices each against PostgreSQL and checks that no counter repeats and every hash links to the previous one. To see why the lock matters, remove `select_for_update()` from `invoices/services.py` and run `python manage.py test tests.test_concurrency`. It fails.

## 6. Webhooks

Run these on the host with `runserver`, as described in [webhooks.md](webhooks.md#try-it-locally), because the receiver listens on your machine. Register the endpoint, start `tools/webhook_receiver.py` with the secret, then issue an invoice. The receiver prints:

```text
OK  ping               (no invoice)  delivery=d56995cd-...
OK  invoice.reported   invoice HOOK-1 is reported (counter 5)  delivery=f5ac2350-...
```

Send a forged message and it is refused:

```bash
curl -s -o /dev/null -w "%{http_code}\n" -X POST http://127.0.0.1:9000/hook \
  -H "X-Gateway-Signature: t=$(date +%s),v1=deadbeef" -d '{"id":"x","event":"ping","data":{}}'
```

It prints `401` and the receiver logs `REJECTED: bad or missing signature`.

Stop the receiver and issue another invoice. The delivery list shows what happened:

```bash
curl -s http://127.0.0.1:8000/v1/webhooks/<id>/deliveries -H "Authorization: Bearer $KEY"
```

`status: pending`, `attempts: 1`, `last_error: ConnectError ...`. Start the receiver again and run `python manage.py sweep_webhooks` once the retry is due (a minute). The message arrives and the status becomes `delivered`. The invoice itself was never affected by the receiver being down.

## 7. Rate limits

Every response to an authenticated request shows the budget:

```bash
curl -si "http://127.0.0.1:8000/v1/invoices?limit=1" -H "Authorization: Bearer $KEY" | grep -i x-ratelimit
```

```text
X-RateLimit-Limit: 600
X-RateLimit-Remaining: 599
X-RateLimit-Reset: 24
```

To see a `429` quickly, start the API with a small write budget and send a burst:

```bash
RATE_LIMIT_WRITE_PER_MINUTE=5 python manage.py runserver
```

The sixth `POST` within the minute gets `429`, `Retry-After: <seconds>` and `{"error": {"code": "throttled", ...}}`. Sending the same request after that wait works. With several workers the count is shared only if `CACHE_URL` points to Redis. The container stack does this. In a test with 3 gunicorn workers and a limit of 10, a burst of 40 writes let 28 through with a per-process counter and exactly 10 with Redis. See [decision 7](decisions/0007-rate-limits-per-api-key.md).

## 8. Metrics and alerts

Start the stack with the monitoring profile (see [monitoring.md](monitoring.md)), then read the metrics:

```bash
curl -s http://127.0.0.1:8000/metrics -H "Authorization: Bearer $(grep ^METRICS_TOKEN= .env | cut -d= -f2)" | grep -E "^gateway_(invoices|oldest|collector|celery)"
```

```text
gateway_invoices{status="pending"} 0.0
gateway_invoices{status="reported"} 12.0
gateway_oldest_unreported_invoice_age_seconds 0.0
gateway_celery_queue_length 0.0
gateway_collector_up{collector="database"} 1.0
gateway_collector_up{collector="queue"} 1.0
```

The request counters add up across the three gunicorn workers: after 12 invoice requests, every scrape shows `gateway_http_requests_total{method="POST",route="v1/invoices",status="201"} 12.0`, whichever worker answered. The route is the URL pattern, so an invoice id never becomes a label.

Without the token you get `401`, and with no `METRICS_TOKEN` set at all the URL is a `404`. A wrong token in Prometheus' config shows up as `up == 0` and the `GatewayDown` alert, with `server returned HTTP status 401 Unauthorized` on http://127.0.0.1:9090/targets.

The alert rules have their own tests:

```bash
promtool test rules deploy/monitoring/alerts.test.yml    # or: python manage.py test tests.test_metrics for the endpoint
```

Open the Grafana dashboard (http://127.0.0.1:3000) while you run the burst from section 7 to see the `429`s appear in "Errors per second (4xx and 5xx)".

## 9. The evidence

```bash
python manage.py test tests            # 138 tests
```

The CI badge in the README shows the same suite on PostgreSQL for two Python versions.
