# Webhooks

Instead of polling `GET /v1/invoices/{id}`, a merchant can register a URL. The gateway calls it when an invoice gets its final answer: `invoice.reported`, `invoice.rejected`, `invoice.blocked` or `invoice.review`. `ping` is a test message.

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

## The message

A JSON `POST`:

```json
{"id": "7c1f...", "event": "invoice.reported", "created_at": "2026-12-19T11:50:26Z",
 "data": {"invoice": {"id": "...", "number": "INV-1001", "status": "reported", "counter": 4, "hash": "...",
                      "attempts": 1, "last_http_status": 200, "errors": [], "warnings": [], "reported_at": "..."}}}
```

Headers: `X-Gateway-Event`, `X-Gateway-Delivery` (the same as `id` in the body) and `X-Gateway-Signature: t=<unix seconds>,v1=<hex>`, where `v1` is HMAC-SHA256 of `"<t>.<raw body>"` with the endpoint's secret.

A receiver should check the signature, refuse a `t` older than 5 minutes, answer `2xx` quickly, and ignore a delivery id it has already seen. [tools/webhook_receiver.py](../tools/webhook_receiver.py) does all of that in about 60 lines.

## How delivery behaves

- The message is saved in the same database transaction as the invoice's final status, then sent by a Celery task. A crash cannot lose it or send it for a status that was rolled back ([decision 4](decisions/0004-webhook-outbox.md)).
- Delivery is at least once. Anything but `2xx`, a timeout (10 s) or a network error is retried after 1, 2, 4, 8 ... minutes, 8 attempts in all, then the message is `failed`. `410 Gone` fails at once. Redirects are not followed. Celery beat checks for due messages every minute, and `python manage.py sweep_webhooks` does it by hand.
- Outside development the URL must be `https` and resolve only to public addresses ([decision 6](decisions/0006-webhook-url-safety.md)). `WEBHOOK_ALLOW_INSECURE=1` (the default when `DJANGO_DEBUG=1`) allows `http` and localhost for testing.
- A unit can have 5 endpoints. Secrets are stored encrypted, like the ZATCA keys.

## Try it locally

It needs `runserver`, not the containers, because the receiver listens on your machine.

```bash
python manage.py runserver
# in another terminal:
KEY=...   # from: python manage.py create_api_key --unit 1 --name hooks
SECRET=$(curl -s -X POST http://127.0.0.1:8000/v1/webhooks -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"url":"http://127.0.0.1:9000/hook"}' | python -c "import sys,json; print(json.load(sys.stdin)['secret'])")
python tools/webhook_receiver.py --secret "$SECRET" --port 9000
```

Then send a ping or issue an invoice with the same key. The receiver prints one `OK` line per message, and refuses a message with a wrong signature. Use one key for both steps: a key belongs to one unit, and an invoice only notifies the endpoints of its own unit.
