# Monitoring

The API exposes Prometheus metrics at `GET /metrics`. The container stack can also start Prometheus (with alert rules) and Grafana (with one dashboard).

## Switch it on

`/metrics` is off until a token is set. With no `METRICS_TOKEN` the URL answers `404`.

```bash
# in .env (not committed). Use your own values:
echo "METRICS_TOKEN=$(openssl rand -hex 24)" >> .env
echo "GRAFANA_ADMIN_PASSWORD=$(openssl rand -hex 12)" >> .env

docker compose --env-file .env -f deploy/compose.yml --profile monitoring up -d --build --wait
```

| What | Where |
| --- | --- |
| Metrics | http://127.0.0.1:8000/metrics with `Authorization: Bearer <METRICS_TOKEN>` |
| Prometheus, with alerts at `/alerts` | http://127.0.0.1:9090 |
| Grafana, dashboard "einvoice-gateway" | http://127.0.0.1:3000, user `admin`, password `GRAFANA_ADMIN_PASSWORD` |

All three listen on `127.0.0.1` only. Prometheus and Grafana refuse to start if their secret is missing, so Grafana never runs with its default `admin/admin`. Look at the token with `grep METRICS_TOKEN .env`. Do not paste it in chat or commit it.

```bash
curl -s http://127.0.0.1:8000/metrics -H "Authorization: Bearer $(grep ^METRICS_TOKEN= .env | cut -d= -f2)" | head -30
```

## What is measured

| Metric | Meaning |
| --- | --- |
| `gateway_http_requests_total{method,route,status}` | Requests handled. `route` is the URL pattern (`v1/invoices/<uuid:uuid>`), never the real path. Unknown URLs are `unmatched` and unusual methods are `other`, so the number of series stays small |
| `gateway_http_request_duration_seconds` | Histogram of response times by method and route |
| `gateway_invoices{status}` | Invoices per status, read from the database at each scrape. Every status is always present, even at 0 |
| `gateway_oldest_unreported_invoice_age_seconds` | How long the oldest `pending` or `retrying` invoice has waited. 0 if none |
| `gateway_webhook_deliveries{status}` | Webhook messages per status |
| `gateway_webhook_oldest_overdue_seconds` | How long the most overdue pending webhook message has been due |
| `gateway_celery_queue_length` | Tasks waiting in the Celery queue in Redis |
| `gateway_collector_up{collector}` | 1 if the database or queue part could be read. If one fails the scrape still works and that part is missing, so a Redis outage does not hide the HTTP numbers |

Two kinds on purpose ([decision 8](decisions/0008-metrics-design.md)): HTTP numbers are counted inside the three gunicorn workers and added together at scrape time, and the business numbers are read from the database and Redis, so they are right after a restart and need nothing from the Celery workers. A `429` is a status like any other, so rate limiting shows up as `status="429"`.

## Alerts

Defined in [deploy/monitoring/alerts.yml](../deploy/monitoring/alerts.yml) and unit-tested with `promtool test rules` (in CI).

| Alert | Fires when |
| --- | --- |
| `GatewayDown` | Prometheus cannot read `/metrics` for 2 minutes. Also what a wrong `METRICS_TOKEN` looks like (the scrape gets `401`) |
| `InvoiceStuckUnreported` | An invoice has waited more than 15 minutes for ZATCA's answer |
| `InvoicesNeedAPerson` | Any invoice has been `blocked` or `review` for 10 minutes. Those are never retried automatically |
| `ServerErrors` | More than 5% of requests are 5xx, with enough traffic for that to mean something |
| `SlowRequests` | 95th percentile response time above 2 seconds for 10 minutes |
| `WebhookBacklog` | A webhook message has been due for more than 10 minutes |
| `CeleryQueueBacklog` | More than 100 tasks waiting for 10 minutes |
| `MetricsPartlyBlind` | The database or queue part of `/metrics` cannot be read |
| `ClientsBeingRateLimited` | More than 1 `429` per second for 10 minutes |

## What this does not do

- **Alerts go nowhere.** There is no Alertmanager, so nothing sends an email or a message. A person has to open the Prometheus alerts page.
- **The Celery workers are not measured themselves.** There are no task durations and no timing of calls to ZATCA. What happens in the workers is seen through the invoice and webhook gauges and the queue length.
- **Each scrape runs a few small queries** (a count per status, two minimums). Fine for this size. For millions of invoices they would need a cheaper source.
- **Counters restart with the web container.** Prometheus handles that, but a graph shows a reset.
- **No TLS on `/metrics`.** It is meant to be read over the compose network or from the same machine.
- **Retention is 7 days** and there is no backup of the metrics data.

## Run the checks yourself

```bash
promtool check rules deploy/monitoring/alerts.yml
promtool test rules deploy/monitoring/alerts.test.yml
python manage.py test tests.test_metrics
```
