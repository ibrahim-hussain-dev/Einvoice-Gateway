# Einvoice-Gateway

einvoice-gateway is an API service that turns a plain JSON invoice into a signed ZATCA Phase 2 XML document and reports it to ZATCA. A POS, ERP or booking system calls one API and gets back the signed invoice, its QR code and its reporting status.

It is a portfolio project, tested only against the ZATCA developer sandbox. It is not a ZATCA-approved product.

## Status

| Part | State |
| --- | --- |
| Sandbox spike | Done. See [docs/spike-findings.md](docs/spike-findings.md) |
| Chain, signing and reporting core | Done: units, locked counter, idempotency, retry, tests |
| HTTP API with API keys, idempotency, OpenAPI | Done |
| Webhooks, rate limits | Not started |
| Docker image, CI, monitoring | Not started |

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

## Sandbox spike

`spike/` holds the first scripts, which call the library directly:

```bash
python spike/day1.py
python spike/day2.py
python spike/read_xml.py out/INV-0001.xml
```

Private keys and chain state from these scripts go to `.local/`, and signed XML to `out/`. Both are ignored by git.
