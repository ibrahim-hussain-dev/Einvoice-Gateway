# 8. Metrics: counted in the workers for HTTP, read from the database for business state

## Context

The questions worth alerting on are "is the API failing or slow?" and "is any invoice stuck?". gunicorn runs three worker processes, and a plain counter lives in one process: a scrape would see one worker's numbers, chosen at random. The Celery workers run in other containers and are not scraped at all.

## Decision

- HTTP requests and response times use `prometheus_client` in multiprocess mode. Each worker writes its counters to files in `PROMETHEUS_MULTIPROC_DIR` and the `/metrics` view adds them up. `deploy/gunicorn.conf.py` empties the directory at start and marks a worker dead when it exits.
- Everything about the state of the system (invoices per status, the age of the oldest unreported invoice, webhook backlog, queue length) is read from PostgreSQL and Redis at the moment `/metrics` is called. It never depends on which process handled what.
- Labels are bounded. The route label is the URL pattern, unknown URLs are `unmatched`, unusual methods are `other`. No id, key or customer value is ever a label.
- `/metrics` needs `METRICS_TOKEN`, compared in constant time. With no token set the endpoint does not exist. An API key is not accepted there.
- The two parts of `/metrics` fail separately. If the database or Redis cannot be read, that part is left out, `gateway_collector_up` says 0 for it, and the rest is still served.

## Consequences

- Measured with 3 gunicorn workers: 12 invoice requests were counted as exactly 12 on every one of 6 scrapes, whichever worker answered.
- The business gauges are always correct, including right after a restart. The cost is a few queries per scrape.
- Time spent in Celery tasks and in calls to ZATCA is not measured. Adding it needs Celery-side metrics and something to scrape them.
- With no Alertmanager, alerts are visible but not delivered.
