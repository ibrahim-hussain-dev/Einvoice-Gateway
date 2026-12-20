# 3. Idempotency by key and request fingerprint

## Context

A POS that loses its connection will repeat `POST /v1/invoices`. Without protection, one sale becomes two invoices and two counters, which cannot be undone in a chain.

## Decision

`POST /v1/invoices` requires an `Idempotency-Key` header. The gateway stores the key and a SHA-256 fingerprint of the canonical JSON body. The same key with the same body returns the stored invoice (`200` and `Idempotent-Replayed: true`). The same key with a different body is `409 idempotency_key_reused`. The check runs inside the chain-head lock, so two identical requests sent at the same moment also create one invoice. The invoice number is unique per unit as well (`409 duplicate_invoice_number`).

## Consequences

- Clients must generate a key per sale and keep it for retries.
- Keys are stored for the life of the invoice. There is no expiry yet.
- The fingerprint covers the body, so a client cannot change the amount on a retry and still get the old invoice back.
