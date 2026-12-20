# 2. Sign once, store the signed XML, resend it

## Context

Reporting can fail without a verdict: a timeout, a 5xx, a worker that dies after sending. Signing again would produce a different hash and break the chain that later invoices already link to.

## Decision

The signed XML, hash, QR code, counter and previous hash are stored when the invoice is created and never change (`reporting.services.signed_from` rebuilds the submission from the stored row). Every retry resends exactly that. The ZATCA request is made outside any database transaction or lock; the answer is then written under a row lock, and a worker that finds the invoice already finished does nothing.

## Consequences

- Retrying is safe for the chain. In the sandbox, sending the same invoice twice returned `REPORTED` both times. Production may answer differently (for example `409`), which the code maps to `review` and does not assume.
- Two workers can send the same invoice at once. That is accepted, because the second answer is discarded.
- A rejected invoice is never resent. ZATCA judged it, so the fix is a new invoice.
