# Einvoice-Gateway

[![CI](https://github.com/ibrahim-hussain-dev/Einvoice-Gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/ibrahim-hussain-dev/Einvoice-Gateway/actions/workflows/ci.yml)

einvoice-gateway is an API service that turns a plain JSON invoice into a signed ZATCA Phase 2 XML document and reports it to ZATCA. A POS, ERP or booking system calls one API and gets back the signed invoice, its QR code and its reporting status.

It is a portfolio project, tested only against the ZATCA developer sandbox. It is not a ZATCA-approved product.

## Status

| Part | State |
| --- | --- |
| Sandbox spike | Done. See [docs/spike-findings.md](docs/spike-findings.md) |
| Chain, signing and reporting core | Done: units, locked counter, idempotency, retry, tests |
| HTTP API with API keys, idempotency, OpenAPI | Done |
| API key revoke and list commands | Done |
| GitHub Actions CI (tests on PostgreSQL, Docker build) | Done |
| Docker image and full compose stack | Done |
| Webhooks: signed, retried, with delivery history | Done |
| Rate limits, monitoring | Not started |

The full plan is in [docs/PRD.md](docs/PRD.md).

## How it works

1. `issue_invoice` locks the unit's chain-head row, gives the invoice the next counter and the previous hash, signs it, stores it and moves the head, in one database transaction. A failure rolls everything back, so a counter is never lost or reused.
2. A Celery task sends the stored invoice to ZATCA and records the answer. A retry resends the identical signed invoice and never signs again.
3. A rejected invoice stays in the chain. The next invoice chains from it.
4. All ZATCA code sits behind `zatca/base.py`. `zatca/library.py` wraps `zatca-tools-sdk`. `zatca/fake.py` is a stand-in for tests.

## Set up

Needs Python 3.10 or later and Docker.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

docker compose -f deploy/compose.dev.yml up -d --wait
cp .env.example .env
echo "CREDENTIALS_ENCRYPTION_KEY=$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')" >> .env

python manage.py migrate
python manage.py test tests
```

## Try it against the sandbox

```bash
python manage.py onboard_sandbox_unit --name "Demo unit"
python manage.py demo_flow --unit 1 --count 3
```

## Use the API

```bash
python manage.py create_api_key --unit 1 --name "my laptop"   # prints the key once
python manage.py runserver
```

Keys are stored only as hashes, so a lost key cannot be looked up. To see which keys exist, or to switch one off (for example after it was pasted somewhere it should not be):

```bash
python manage.py list_api_keys
python manage.py revoke_api_key --id 2     # takes effect on the next request
```

Interactive docs are at http://127.0.0.1:8000/v1/docs. Issue an invoice:

```bash
curl -X POST http://127.0.0.1:8000/v1/invoices \
  -H "Authorization: Bearer $KEY" \
  -H "Idempotency-Key: order-1001" \
  -H "Content-Type: application/json" \
  -d '{"type":"simplified","number":"INV-1001","items":[{"name":"Consulting","quantity":2,"unit_price":50}]}'
```

| Endpoint | What it does |
| --- | --- |
| `POST /v1/invoices` | Sign the next invoice in the unit's chain and queue it for ZATCA. `201`, or `200` when the same `Idempotency-Key` and body are sent again |
| `GET /v1/invoices` | List, newest first. `?status=` and `?limit=` |
| `GET /v1/invoices/{id}` | Status, counter, hashes, QR and ZATCA's errors and warnings |
| `GET /v1/invoices/{id}/xml` | The signed XML (ZATCA's stamped copy for a cleared invoice) |
| `POST /v1/invoices/{id}/retry` | Send a `blocked` or `review` invoice again. A `rejected` one cannot be retried |
| `GET /healthz`, `GET /readyz` | Liveness and readiness |

Status flow: `pending`, then `reported`, `rejected`, `blocked` or `review`. `retrying` means ZATCA gave no answer and the same invoice will be sent again.

With `CELERY_TASK_ALWAYS_EAGER=1` (the default in `.env.example`) the report runs inside the request, so no worker is needed. For a real queue, unset it and run `celery -A config worker -l info` and `celery -A config beat -l info`.

## Webhooks

Instead of polling `GET /v1/invoices/{id}`, a merchant can register a URL and the gateway calls it when an invoice gets its final answer: `invoice.reported`, `invoice.rejected`, `invoice.blocked` or `invoice.review`. `ping` is a test message.

```bash
curl -X POST http://127.0.0.1:8000/v1/webhooks -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"url":"https://example.com/hooks/einvoice"}'     # the response holds "secret" once. Store it
curl -X POST http://127.0.0.1:8000/v1/webhooks/<id>/ping -H "Authorization: Bearer $KEY"
curl http://127.0.0.1:8000/v1/webhooks/<id>/deliveries -H "Authorization: Bearer $KEY"   # what was sent, and how it went
```

| Endpoint | What it does |
| --- | --- |
| `POST /v1/webhooks` | Register a URL. Returns the signing secret once |
| `GET /v1/webhooks` | List active endpoints |
| `DELETE /v1/webhooks/{id}` | Stop sending. The history stays readable |
| `POST /v1/webhooks/{id}/ping` | Send a test message |
| `GET /v1/webhooks/{id}/deliveries` | Every message with status, attempts and the last error. `?status=` filters |

A message is a JSON `POST`:

```json
{"id": "7c1f...", "event": "invoice.reported", "created_at": "2026-12-19T11:50:26Z",
 "data": {"invoice": {"id": "...", "number": "INV-1001", "status": "reported", "counter": 4, "hash": "...",
                      "attempts": 1, "last_http_status": 200, "errors": [], "warnings": [], "reported_at": "..."}}}
```

Headers: `X-Gateway-Event`, `X-Gateway-Delivery` (same as `id` in the body) and `X-Gateway-Signature: t=<unix seconds>,v1=<hex>`, where `v1` is HMAC-SHA256 of `"<t>.<raw body>"` with the secret. A receiver should check the signature, refuse a `t` older than 5 minutes, answer `2xx` quickly, and ignore a delivery id it has already seen. [tools/webhook_receiver.py](tools/webhook_receiver.py) does all of that in 60 lines.

How it behaves:

- The message is saved in the same database transaction as the invoice's final status, then sent by a Celery task. A crash cannot lose it or send it for a status that was rolled back.
- Delivery is at least once. Anything but `2xx`, a timeout (10 s) or a network error is retried after 1, 2, 4, 8 ... minutes, 8 attempts in all, then the message is marked `failed`. `410 Gone` fails at once. Redirects are not followed. Celery beat checks for due messages every minute (`python manage.py sweep_webhooks` does it by hand).
- Outside development the URL must be `https` and every address it resolves to must be public, so a merchant cannot aim the gateway at an internal address. `WEBHOOK_ALLOW_INSECURE=1` (the default when `DJANGO_DEBUG=1`) allows `http` and localhost for testing. Known gap: the address is checked and then looked up again to connect, so a hostile DNS server could change its answer in between.
- A unit can have 5 endpoints. Secrets are stored encrypted, like the ZATCA keys.

Try it locally (needs `runserver`, not the containers, because the receiver listens on your machine):

```bash
python manage.py runserver &
python manage.py create_api_key --unit 1 --name hooks      # copy the key into KEY=
curl -s -X POST http://127.0.0.1:8000/v1/webhooks -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" -d '{"url":"http://127.0.0.1:9000/hook"}'
python tools/webhook_receiver.py --secret whsec_THE_SECRET_FROM_THE_RESPONSE --port 9000
```

## Run it in containers

The image runs the API with gunicorn as a non-root user and holds no secrets. The compose file starts the API, a Celery worker, Celery beat, PostgreSQL and Redis, and runs the migrations first.

```bash
echo "DJANGO_SECRET_KEY=$(python -c 'import secrets; print(secrets.token_urlsafe(50))')" >> .env
docker compose --env-file .env -f deploy/compose.yml up -d --build --wait
docker compose --env-file .env -f deploy/compose.yml run --rm web python manage.py onboard_sandbox_unit --name "Demo unit"
docker compose --env-file .env -f deploy/compose.yml run --rm web python manage.py create_api_key --unit 1 --name "my laptop"
```

The API is then on http://127.0.0.1:8000. The `.env` file is read by compose only to fill in the two secrets. It is not copied into the image (see `.dockerignore`). Stop it with `docker compose --env-file .env -f deploy/compose.yml down` (add `-v` to delete the database too).

## Continuous integration

`.github/workflows/ci.yml` runs on every push and pull request: Django checks, a check that no model change is missing its migration, OpenAPI validation, and the full test suite against PostgreSQL 16 on Python 3.13 and 3.14. A second job builds the Docker image, starts it and calls `/healthz`.

## Sandbox spike

`spike/` holds the first scripts, which call the library directly:

```bash
python spike/day1.py
python spike/day2.py
python spike/read_xml.py out/INV-0001.xml
```

Private keys and chain state from these scripts go to `.local/`, and signed XML to `out/`. Both are ignored by git.
