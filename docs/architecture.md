# Architecture

einvoice-gateway is a Django monolith. PostgreSQL is the source of truth for everything, including the list of invoices and webhook messages that still have to be sent. Redis only carries Celery jobs, so losing Redis delays work and loses none.

## Components

```mermaid
flowchart LR
    C[POS, ERP or booking system] -->|"POST /v1/invoices<br/>API key and Idempotency-Key"| A[Django API<br/>gunicorn]
    A -->|"one transaction:<br/>lock chain head, sign, save"| DB[(PostgreSQL)]
    A -->|"after commit: queue job.<br/>Rate-limit counters"| R[(Redis)]
    R --> W[Celery worker]
    B[Celery beat<br/>sweeps every 1 and 5 minutes] --> R
    W <-->|"status and webhook outbox"| DB
    W -->|"signed XML"| Z[ZATCA sandbox]
    W -->|"signed webhook"| M[Merchant endpoint]
    P[Prometheus] -->|"GET /metrics, token"| A
    P --> G[Grafana]
```

| Part | Job |
| --- | --- |
| `api` | HTTP layer: API key authentication, rate limits, idempotency headers, error shape, OpenAPI, `/metrics` |
| `units` | A unit is one ZATCA identity with its own key and its own invoice chain. Also API keys and the credential encryption |
| `invoices` | `issue_invoice`: the locked, transactional step that gives an invoice its counter and signs it. For a credit or debit note it also checks the original invoice and the credit cap under the same lock |
| `reporting` | Sends stored invoices to ZATCA, maps the answer to a status, retries and sweeps |
| `webhooks` | Endpoints, the outbox of messages, signing, delivery with retries |
| `zatca` | The only code that knows ZATCA. `base.py` is the interface, `library.py` wraps `zatca-tools-sdk`, `fake.py` is the test stand-in |

## From request to final answer

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant D as PostgreSQL
    participant W as Worker
    participant Z as ZATCA
    participant M as Merchant endpoint
    C->>A: POST /v1/invoices (Idempotency-Key)
    A->>D: BEGIN, lock the unit's chain head
    D-->>A: last counter and hash
    A->>A: build XML, hash, sign, QR (explicit counter and previous hash)
    A->>D: save invoice, move chain head, COMMIT
    A-->>C: 201, status pending
    A->>W: queue report job (after commit)
    W->>Z: send the stored signed XML
    alt accepted
        Z-->>W: 200 or 202
        W->>D: status reported, plus webhook message, one transaction
    else rejected
        Z-->>W: 400 with errors
        W->>D: status rejected (stays in the chain), plus webhook message
    else no verdict
        W->>D: status retrying, send the same invoice again later
    end
    W->>M: signed webhook, retried until 2xx
```

## Invoice status

```mermaid
stateDiagram-v2
    [*] --> pending: signed and committed
    pending --> reported: 200 or 202
    pending --> rejected: 400, ZATCA judged the invoice
    pending --> retrying: timeout, 429, 5xx, no verdict
    pending --> blocked: 401 or 403
    pending --> review: 409 or any other unexpected answer
    retrying --> reported
    retrying --> rejected
    retrying --> retrying
    retrying --> blocked
    retrying --> review
    blocked --> pending: manual retry
    review --> pending: manual retry
    reported --> [*]
    rejected --> [*]
```

`reported`, `rejected`, `blocked` and `review` each create one webhook message per active endpoint. A rejected invoice is final: the fix is a new invoice, and the rejected one keeps its place in the chain. `blocked` and `review` mean the problem is not the invoice (credentials, or an answer the code does not understand), so a person can send the same invoice again.

## Data model

```mermaid
erDiagram
    UNIT ||--|| CHAIN_HEAD : has
    UNIT ||--o{ API_KEY : has
    UNIT ||--o{ INVOICE : issues
    UNIT ||--o{ WEBHOOK_ENDPOINT : registers
    WEBHOOK_ENDPOINT ||--o{ WEBHOOK_DELIVERY : receives
    INVOICE ||--o{ WEBHOOK_DELIVERY : causes

    UNIT {
        string name
        string vat_number
        text credentials_encrypted
    }
    CHAIN_HEAD {
        int icv
        string last_hash
    }
    API_KEY {
        string prefix
        string key_hash
        datetime revoked_at
    }
    INVOICE {
        string number
        int icv
        string pih
        string invoice_hash
        text xml
        string status
        string idempotency_key
        string request_fingerprint
    }
    WEBHOOK_ENDPOINT {
        string url
        text secret_encrypted
        bool active
    }
    WEBHOOK_DELIVERY {
        string event
        json payload
        string status
        int attempts
        datetime next_attempt_at
    }
```

The database enforces the rules that matter, so a bug in the code cannot break them:

- `unique(unit, icv)`: a counter is never used twice.
- `unique(unit, idempotency_key)` and `unique(unit, number)`: no duplicate invoices.
- `unique(endpoint, invoice, event)`: one webhook message per endpoint, invoice and event.
- `icv >= 1` on invoices and `icv >= 0` on the chain head.

## How the chain stays correct

Every invoice carries a counter (ICV) and the hash of the previous invoice (PIH). `issue_invoice` runs in one transaction:

1. `SELECT ... FOR UPDATE` on the unit's chain-head row. Other requests for the same unit wait here. Other units are not affected.
2. Look up the idempotency key. Same key and same body returns the stored invoice. Same key and a different body is refused.
3. Counter = head + 1. Previous hash = the head's hash. Sign with exactly these values.
4. Check that the signer used them, save the invoice, move the head, commit.

If anything fails after step 1, the transaction rolls back and the counter was never used. The tests cover 8 parallel writers (no shared counter, no gap, chain intact), the same request sent in parallel (one invoice), and a failure after signing (counter rolled back). Removing the lock makes the concurrency tests fail, so they test the lock and not just the happy path.

## What happens when something fails

| Failure | Result |
| --- | --- |
| API process dies while issuing | The transaction rolls back. No counter is used, no invoice exists |
| Redis is down when an invoice is issued | The invoice is saved and returned as `pending`. Celery beat finds it within 5 minutes and queues it. The rate limiter cannot count, so it lets requests through and logs a warning ([decision 7](decisions/0007-rate-limits-per-api-key.md)) |
| Worker dies while sending | The invoice is still `pending` or `retrying`. The sweep queues it again. The same signed invoice is sent, never a new signature |
| ZATCA does not answer or returns 5xx | `retrying`, resent after 30 s, 1 min, 2 min ... up to 1 hour |
| ZATCA returns 401 or 403 | `blocked`. Fix the credentials, then retry by hand |
| ZATCA returns something unexpected (409, other 4xx) | `review`. The code does not guess |
| Merchant endpoint is down | The webhook message stays `pending` and is retried after 1, 2, 4, 8 ... minutes, 8 attempts in all, then `failed`. The invoice itself is unaffected |
| Worker dies after taking a webhook message | The message is reserved for 5 minutes, then another worker takes it. It may arrive twice, so receivers ignore a delivery id they have seen |
| The webhook code itself raises an error | Caught inside a savepoint. The invoice status is still saved |

## Security

- ZATCA private keys, CSID secrets and webhook secrets are encrypted at rest (Fernet) with a key held outside the database. API keys are stored only as SHA-256 hashes.
- Every API query is scoped to the unit that owns the API key. Another unit's invoice or webhook answers `404`.
- `/metrics` needs its own token, and does not exist if none is set ([decision 8](decisions/0008-metrics-design.md)).
- Each API key has a read and a write budget per minute, counted in Redis. Over budget answers `429` with `Retry-After` ([decision 7](decisions/0007-rate-limits-per-api-key.md)).
- Webhook URLs must be https and resolve only to public addresses; redirects are not followed; messages are signed with a timestamp ([decision 6](decisions/0006-webhook-url-safety.md)).
- Only ZATCA's test VAT number and invented data are used. ZATCA's SDK files are not committed. No secret is in the repository or the image.
