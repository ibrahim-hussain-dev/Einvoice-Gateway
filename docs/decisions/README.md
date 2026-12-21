# Decision records

Short notes on choices that were not obvious, and why they were made. Each one says what the code does today, so it can be checked.

1. [The gateway enforces the invoice chain, not the sandbox](0001-chain-is-enforced-by-the-gateway.md)
2. [Sign once, store the signed XML, resend it](0002-sign-once-resend-the-same-invoice.md)
3. [Idempotency by key and request fingerprint](0003-idempotency-key-and-fingerprint.md)
4. [Webhooks go through a transactional outbox](0004-webhook-outbox.md)
5. [One API key belongs to one unit; there is no tenant model yet](0005-units-instead-of-tenants.md)
6. [Webhook URLs are checked before they are called](0006-webhook-url-safety.md)
7. [Rate limits per API key, counted in Redis, failing open](0007-rate-limits-per-api-key.md)
8. [Metrics: counted in the workers for HTTP, read from the database for business state](0008-metrics-design.md)
9. [Credit and debit notes: the gateway checks what ZATCA's sandbox does not](0009-credit-and-debit-notes.md)
10. [PDF/A-3 output: drawn from the XML, printed only when the invoice may be shown](0010-pdf-output.md)
