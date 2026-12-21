# API reference

The same information is served as interactive docs at `/v1/docs` and as the schema at `/v1/schema`. A copy of the schema is committed as [openapi.yaml](openapi.yaml), and CI fails if it is out of date.

Every request except `/healthz` and `/readyz` needs `Authorization: Bearer <api key>`. A key belongs to one unit. It sees only that unit's invoices and webhooks, and anything else answers `404`. Create keys with `python manage.py create_api_key --unit 1 --name "my laptop"`. The key is shown once and only its hash is stored. `list_api_keys` and `revoke_api_key --id N` manage them.

## Invoices

| Endpoint | What it does |
| --- | --- |
| `POST /v1/invoices` | Sign the next invoice in the unit's chain and queue it for ZATCA. `201`, or `200` with `Idempotent-Replayed: true` when the same `Idempotency-Key` and body are sent again |
| `GET /v1/invoices` | List, newest first. `?status=`, `?limit=`, `?offset=` |
| `GET /v1/invoices/{id}` | Status, counter, hashes, QR, attempts, and ZATCA's errors and warnings |
| `GET /v1/invoices/{id}/xml` | The signed XML (ZATCA's stamped copy for a cleared invoice) |
| `GET /v1/invoices/{id}/pdf` | The printed invoice, PDF/A-3 with the XML inside (see [Printing](#printing)) |
| `POST /v1/invoices/{id}/retry` | Send a `blocked` or `review` invoice again. `202`. Any other status is `409 not_retryable` |
| `GET /healthz`, `GET /readyz` | Liveness, and readiness (`503` when the database cannot be reached) |

```bash
curl -X POST http://127.0.0.1:8000/v1/invoices \
  -H "Authorization: Bearer $KEY" \
  -H "Idempotency-Key: order-1001" \
  -H "Content-Type: application/json" \
  -d '{"type":"simplified","number":"INV-1001","items":[{"name":"Consulting","quantity":2,"unit_price":50}]}'
```

The response is the invoice as stored, for example (QR shortened):

```json
{
  "id": "f6f5ab3c-fe5e-4863-b877-f4ff13a3cc1a",
  "number": "INV-1001",
  "invoice_type": "simplified",
  "kind": "invoice",
  "original_invoice": null,
  "reason": "",
  "total": "115.00",
  "status": "pending",
  "counter": 4,
  "hash": "W+P3XC8NJ5Z49asyvOgFbfeywVBmcVh/pyX+xqp6s2c=",
  "previous_hash": "/ajo0/P99y0nIe1inpw5BLyXXZ+oNDattng6SSugWjs=",
  "qr": "ARRTYW5kYm94...",
  "attempts": 0,
  "last_http_status": null,
  "errors": [],
  "warnings": [],
  "created_at": "2026-12-19T11:15:49.953889Z",
  "reported_at": null
}
```

`previous_hash` is the `hash` of counter 3. That link is the chain. The first invoice of a unit links to ZATCA's fixed initial hash.

### Standard invoices, credit notes and debit notes

`type` is `simplified` (B2C: reported to ZATCA) or `standard` (B2B: cleared by ZATCA). A standard invoice needs a `buyer`. For one that ZATCA cleared, `status` is `reported` and `GET /v1/invoices/{id}/xml` returns ZATCA's stamped copy. Share a standard invoice with the buyer only after that.

```bash
# a standard invoice
curl -X POST http://127.0.0.1:8000/v1/invoices -H "Authorization: Bearer $KEY" -H "Idempotency-Key: order-2001" -H "Content-Type: application/json" \
  -d '{"type":"standard","number":"INV-2001","items":[{"name":"Consulting","quantity":2,"unit_price":100}],
       "buyer":{"name":"Buyer Trading Co.","vat_number":"399999999800003",
                "address":{"street":"King Fahd Road","building_number":"8228","district":"Al Olaya","city":"Riyadh","postal_code":"12244"}}}'

# once INV-2001 is reported: a credit note for half of it
curl -X POST http://127.0.0.1:8000/v1/invoices -H "Authorization: Bearer $KEY" -H "Idempotency-Key: credit-2001-a" -H "Content-Type: application/json" \
  -d '{"type":"standard","kind":"credit","number":"CN-2001","original_invoice":"INV-2001","reason":"Returned goods",
       "items":[{"name":"Consulting","quantity":1,"unit_price":100}],"buyer":{...same buyer...}}'
```

A credit or debit note (`kind` `credit` or `debit`) needs `original_invoice` (the number of the invoice it adjusts) and `reason`. ZATCA's sandbox checks neither the reference nor the amount, so the gateway does ([decision 9](decisions/0009-credit-and-debit-notes.md)):

| Refused with | When |
| --- | --- |
| `400 invalid_invoice` | The signing library finds a problem: no buyer or incomplete buyer address, no `original_invoice`, no `reason`. `details` carry ZATCA's rule codes (for example `BR-KSA-56`) |
| `400 invalid_original_invoice` | `original_invoice` is not an invoice of your unit, or is itself a note |
| `409 original_not_reported` | The original is not accepted by ZATCA yet (or was rejected). Wait for it to be `reported` and send the note again |
| `409 credit_exceeds_original` | Credit notes together would exceed the invoice plus its debit notes. The message says by how much. A credit note ZATCA rejected does not count; one still waiting does |

Nothing is stored and no counter is used when a note is refused. The invoice response shows `original_invoice`, `reason` and `total` (the amount including VAT, as a string).

### Status

`pending` means signed and stored, not yet sent. Then one of `reported` (accepted), `rejected` (ZATCA judged the invoice, final), `blocked` (credentials refused), `review` (an answer the code does not understand). `retrying` means ZATCA gave no verdict and the same invoice will be sent again. See the [status diagram](architecture.md#invoice-status).

With `CELERY_TASK_ALWAYS_EAGER=1` (the default in `.env.example`) the report runs inside the request, so no worker is needed while developing. The `POST` response still shows the invoice as it was signed (`pending`), and `GET` shows the result.

## Printing

`GET /v1/invoices/{id}/pdf` returns the invoice as `application/pdf` (Arabic and English, with the QR code and the XML attached), drawn from the stored XML on every request ([decision 10](decisions/0010-pdf-output.md)).

| Invoice | Printable |
| --- | --- |
| Standard (B2B), credit or debit note | Only after ZATCA cleared it (`reported`). The PDF carries ZATCA's stamped copy |
| Simplified (B2C) | In any state except `rejected` |
| `rejected` | Never |

Otherwise the answer is `409` with `"code": "not_printable"`. `500` with `"code": "pdf_failed"` means the XML could not be drawn. PDFs have their own rate limit (below). The file has not been checked with a PDF/A validator.

## Rate limits

Each API key has a budget per minute: 600 reads (`GET`), 60 writes (`POST`, `DELETE`) and 30 PDFs (`GET .../pdf`). The three are counted apart. The operator can change them with `RATE_LIMIT_READ_PER_MINUTE`, `RATE_LIMIT_WRITE_PER_MINUTE` and `RATE_LIMIT_PDF_PER_MINUTE`, and 0 turns a limit off.

Every response to an authenticated request says where you stand:

| Header | Meaning |
| --- | --- |
| `X-RateLimit-Limit` | The budget for this kind of request (read, write or pdf) |
| `X-RateLimit-Remaining` | What is left in the current minute |
| `X-RateLimit-Reset` | Seconds until the minute ends and the count starts again |

Over the budget you get `429` with the usual error body (`"code": "throttled"`) and `Retry-After: <seconds>`. Wait that long and send the same request again. A repeated `POST` with the same `Idempotency-Key` is safe, so a client can retry blindly. Requests that fail authentication are not counted, and `/healthz` and `/readyz` are not limited.

Windows are fixed minutes, so a client that uses its whole budget at the end of one minute can use it again at the start of the next. See [decision 7](decisions/0007-rate-limits-per-api-key.md).

## Errors

Every error has the same shape:

```json
{"error": {"code": "invalid_invoice", "message": "...", "details": [{"field": "items", "message": "items is required."}]}}
```

| Status | Code | Meaning |
| --- | --- | --- |
| 400 | `invalid_invoice` | The invoice failed validation. `details` lists the fields. No counter was used |
| 400 | `idempotency_key_required` | The header is missing |
| 401 | `authentication_failed` | Missing, unknown or revoked API key |
| 404 | `not_found` | No such resource in your unit |
| 409 | `idempotency_key_reused` | The key was used with a different body |
| 409 | `duplicate_invoice_number` | The number exists in this unit |
| 409 | `not_retryable` | Only `blocked` and `review` invoices can be retried |
| 415 | `unsupported_media_type` | The body is not JSON |
| 429 | `throttled` | Over the rate limit. `Retry-After` says how long to wait |

Webhook endpoints are in [webhooks.md](webhooks.md).
