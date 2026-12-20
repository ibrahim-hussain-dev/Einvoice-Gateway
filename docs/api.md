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

### Status

`pending` means signed and stored, not yet sent. Then one of `reported` (accepted), `rejected` (ZATCA judged the invoice, final), `blocked` (credentials refused), `review` (an answer the code does not understand). `retrying` means ZATCA gave no verdict and the same invoice will be sent again. See the [status diagram](architecture.md#invoice-status).

With `CELERY_TASK_ALWAYS_EAGER=1` (the default in `.env.example`) the report runs inside the request, so no worker is needed while developing. The `POST` response still shows the invoice as it was signed (`pending`), and `GET` shows the result.

## Rate limits

Each API key has a budget per minute: 600 reads (`GET`) and 60 writes (`POST`, `DELETE`). Reads and writes are counted apart. The operator can change both with `RATE_LIMIT_READ_PER_MINUTE` and `RATE_LIMIT_WRITE_PER_MINUTE`, and 0 turns a limit off.

Every response to an authenticated request says where you stand:

| Header | Meaning |
| --- | --- |
| `X-RateLimit-Limit` | The budget for this kind of request (read or write) |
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
