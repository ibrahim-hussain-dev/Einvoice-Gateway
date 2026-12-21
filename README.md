# einvoice-gateway

[![CI](https://github.com/ibrahim-hussain-dev/Einvoice-Gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/ibrahim-hussain-dev/Einvoice-Gateway/actions/workflows/ci.yml)

An API service that turns a plain JSON invoice into a signed ZATCA Phase 2 e-invoice, reports it to ZATCA, and tells the merchant the result. A POS, ERP or booking system calls one endpoint instead of implementing XML signing, hash chaining, QR codes and retry rules itself.

**This is a portfolio project, tested only against the ZATCA developer sandbox.** It is not a ZATCA-approved product and has never touched production or real taxpayer data. See [what it does not do](#what-it-does-not-do).

## Why this is harder than it looks

ZATCA requires every invoice from a device to be linked to the one before it: a counter that must never repeat or skip, and the hash of the previous invoice. A web API with retries and parallel requests breaks this easily. The sandbox does not help, because it accepted a wrong previous hash, a repeated counter and a skipped counter in the [spike](docs/spike-findings.md). So the gateway has to keep the chain correct on its own:

- **A gapless chain under concurrency.** The counter comes from one database row per unit, locked while the invoice is signed. A failure rolls the counter back. PostgreSQL also refuses a repeated counter. Tested with parallel writers on PostgreSQL.
- **No duplicate invoices.** `POST /v1/invoices` needs an `Idempotency-Key`. Repeating a request returns the same invoice. Reusing the key with a different body is refused.
- **Retries that never re-sign.** The signed invoice is stored once. A timeout, a 5xx or a crashed worker leads to the identical invoice being sent again, never a new signature that would break the chain.
- **A noisy client cannot starve the others.** Each API key has a read and a write budget per minute, counted in Redis so all workers share it. Over budget gets `429` with `Retry-After`.
- **You can see when it is unhealthy.** `/metrics` (token protected) feeds Prometheus alerts such as "an invoice has waited 15 minutes" or "5% of requests fail", and a Grafana dashboard. The alert rules have their own unit tests.
- **Honest outcomes.** ZATCA's answers map to `reported`, `rejected`, `blocked` (credentials), `review` (unexpected) or `retrying`. The code does not guess when ZATCA says something unexpected.
- **Webhooks that cannot lie.** The message is saved in the same transaction as the final status, signed, retried with backoff, and every attempt is visible through the API.

```mermaid
flowchart LR
    C[POS, ERP or booking system] -->|"POST /v1/invoices<br/>API key and Idempotency-Key"| A[Django API]
    A -->|"one transaction:<br/>lock chain head, sign, save"| DB[(PostgreSQL)]
    A -->|"after commit"| R[(Redis)]
    R --> W[Celery worker and beat]
    W <--> DB
    W -->|"signed XML"| Z[ZATCA sandbox]
    W -->|"signed webhook"| M[Merchant endpoint]
```

More in [docs/architecture.md](docs/architecture.md): sequence, status and data diagrams, and what happens when each part fails.

## See it work

A real run against the ZATCA sandbox. Each invoice links to the one before it (`previous` equals the hash above it), the first links to ZATCA's fixed initial hash, and all four were accepted with HTTP 200:

| counter | status | hash | previous hash |
| --- | --- | --- | --- |
| 1 | reported | `XU+fvJfI6flC...` | `NWZlY2ViNjZm...` (initial) |
| 2 | reported | `iage2uNQDoNp...` | `XU+fvJfI6flC...` |
| 3 | reported | `/ajo0/P99y0n...` | `iage2uNQDoNp...` |
| 4 | reported | `W+P3XC8NJ5Z4...` | `/ajo0/P99y0n...` |

Counters 1 to 3 came from the `demo_flow` command and counter 4 from `POST /v1/invoices`. Sending that request again returned the same invoice with `200` and `Idempotent-Replayed: true`. In the Docker stack, a worker container took a new invoice from Redis and reported it to the sandbox about a second after the request. A step-by-step demo is in [docs/demo.md](docs/demo.md).

## Quick start

Needs Docker. This starts the API, a Celery worker, Celery beat, PostgreSQL and Redis, and talks to the ZATCA sandbox, so it needs internet access.

```bash
git clone https://github.com/ibrahim-hussain-dev/Einvoice-Gateway.git && cd Einvoice-Gateway
cp .env.example .env
echo "CREDENTIALS_ENCRYPTION_KEY=$(openssl rand -base64 32 | tr '+/' '-_')" >> .env   # back this up. Losing it loses every stored key
echo "DJANGO_SECRET_KEY=$(openssl rand -hex 32)" >> .env

docker compose --env-file .env -f deploy/compose.yml up -d --build --wait
docker compose --env-file .env -f deploy/compose.yml run --rm -T web python manage.py onboard_sandbox_unit --name "Demo unit"
docker compose --env-file .env -f deploy/compose.yml run --rm -T web python manage.py create_api_key --unit 1 --name "my laptop"   # prints the key once
```

Then issue an invoice (interactive docs are at http://127.0.0.1:8000/v1/docs):

```bash
KEY=egw_...   # the key printed above
curl -X POST http://127.0.0.1:8000/v1/invoices \
  -H "Authorization: Bearer $KEY" -H "Idempotency-Key: order-1001" -H "Content-Type: application/json" \
  -d '{"type":"simplified","number":"INV-1001","items":[{"name":"Consulting","quantity":2,"unit_price":50}]}'
curl "http://127.0.0.1:8000/v1/invoices?limit=1" -H "Authorization: Bearer $KEY"      # status becomes "reported"
```

To develop without containers, see [docs/development.md](docs/development.md).

## How it was checked

- **186 automated tests**, run in CI on every push against PostgreSQL 16 on Python 3.13 and 3.14. They cover the chain, idempotency, rollback, parallel writers, every ZATCA outcome, retries, unit isolation, API keys, the whole webhook path, the rate limiter (including 60 threads against a real Redis), the metrics, and standard invoices with credit and debit notes (including 8 parallel credit notes against one invoice), and the PDF rules and the file the real library draws.
- **The tests were tried against deliberate bugs.** Removing the chain lock, allowing private webhook addresses, following redirects, dropping the body from the signature, removing the replay window, sharing one counter between keys, making the counter non-atomic and failing closed each made a test fail.
- **CI** also checks that no model change lacks a migration, that the OpenAPI schema is valid and matches the committed [docs/openapi.yaml](docs/openapi.yaml), and that the Docker image builds and answers.
- **The sandbox was probed on purpose** ([spike findings](docs/spike-findings.md)): a set of deliberately wrong invoices, to learn what ZATCA's sandbox checks and what the gateway must check itself.

## What it does not do

Read this before relying on anything here.

- **Sandbox only.** Production behaviour is unverified: whether it requires counter order, and which chain, signature and duplicate checks it adds.
- **The signature is not independently validated.** The sandbox signs with a shared sample certificate. A check with ZATCA's own SDK has not been done.
- **Standard (B2B) invoices and credit/debit notes are tested against ZATCA's sandbox once, not in production.** A probe sent ten documents ([spike findings](docs/spike-findings.md#week-9-standard-invoices-and-credit-and-debit-notes)): clearance, credit and debit notes were accepted, and so were a credit note for an invoice that does not exist and one for twice the amount. The gateway enforces those rules itself ([decision 9](docs/decisions/0009-credit-and-debit-notes.md)); production may add checks that are not covered. Printed invoices (PDF/A-3) come from the signing library and their conformance has **not** been checked with a PDF/A validator ([decision 10](docs/decisions/0010-pdf-output.md)).
- **No tenant layer.** An API key belongs to one unit ([decision 5](docs/decisions/0005-units-instead-of-tenants.md)). Units are created by a command, not an API.
- **Alerts are not delivered anywhere.** Prometheus shows them, but there is no Alertmanager, and the Celery workers' own timings and ZATCA call latency are not measured ([monitoring](docs/monitoring.md#what-this-does-not-do)).
- **Not yet built:** an Ansible or Terraform deployment, backups and a restore drill, load tests. The plan for them is in the [PRD](docs/PRD.md#17-implementation-status-and-changes-from-the-plan).
- **Webhook gap:** the URL safety check and the connection use two separate DNS lookups ([decision 6](docs/decisions/0006-webhook-url-safety.md)).
- **Rate limits are fixed windows and fail open.** A Redis outage removes the limit (the service keeps working), and a client can burst up to twice its budget across a minute boundary ([decision 7](docs/decisions/0007-rate-limits-per-api-key.md)).
- **Little load testing.** The stack has run with 3 gunicorn workers behind one Redis and one PostgreSQL, but not under sustained load, and not as several API servers.

## Documentation

| | |
| --- | --- |
| [Architecture](docs/architecture.md) | Components, flows, status and data diagrams, failure behaviour, security |
| [Decision records](docs/decisions/README.md) | Ten choices and why they were made |
| [API reference](docs/api.md) | Endpoints, status flow, errors. Also served at `/v1/docs` |
| [Webhooks](docs/webhooks.md) | Events, signature, retries, a local receiver |
| [Monitoring](docs/monitoring.md) | Metrics, Prometheus alerts, the Grafana dashboard |
| [Demo script](docs/demo.md) | A 10 minute walk through everything above |
| [Development](docs/development.md) | Local setup, commands, tests |
| [PRD](docs/PRD.md) | The original plan, with its [status](docs/PRD.md#17-implementation-status-and-changes-from-the-plan) |
| [Spike findings](docs/spike-findings.md) | What the ZATCA sandbox does and does not check |

## Stack

Python, Django 5.2 and Django REST Framework, PostgreSQL 16, Redis, Celery, `zatca-tools-sdk`, drf-spectacular (OpenAPI), prometheus_client, Prometheus, Grafana, gunicorn, Docker Compose, GitHub Actions.

## Security notes

Private keys, ZATCA secrets and webhook secrets are encrypted at rest. API keys are stored as hashes and shown once. Everything is scoped to the key's unit. Only ZATCA's test VAT number and invented data are used, and no secret is in this repository or the Docker image (`.env` is ignored by git and by `.dockerignore`).
