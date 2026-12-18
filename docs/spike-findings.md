# Sandbox spike findings

Run on 2026-12-18 against the ZATCA developer sandbox, using `zatca-tools-sdk` 0.1.4 and the scripts in `spike/`.
Everything here is about the **sandbox**. Production may behave differently.

## Result

Go. The library onboards, signs and reports from chain state we supply, so the gateway's database can own the counter and the previous hash.

## Day 1: one invoice

| Question | Answer |
| --- | --- |
| Does onboarding work (CSR, compliance checks, production CSID)? | Yes |
| Is a simplified invoice reported? | `REPORTED`, HTTP 200 |
| Can we pass our own counter (`icv`) and previous hash (`pih`)? | Yes, per invoice |
| What happens when the same invoice is sent again? | `REPORTED`, HTTP 200. No error |

## Days 2 and 3: deliberately broken invoices

| Probe | Sandbox answer |
| --- | --- |
| Item name changed inside the signed XML | `REPORTED` |
| Hash header differs from the hash in the QR code | **Rejected**: `invoiceHash_QRCODE_INVALID` |
| Previous hash is wrong | `REPORTED` |
| Counter repeated | `REPORTED` |
| Counter skips ahead by 5 | `REPORTED` |
| Next invoice after the rejected one, chained from it | `REPORTED` |

## What this means

1. **The sandbox checks very little.** It compared the header hash with the QR hash and nothing else we tried. `REPORTED` is not proof that an invoice, its signature or its chain is valid.
2. **The gateway must enforce the chain itself.** One locked chain-head row per unit, a unique counter per unit in the database, and the previous hash always taken from the previous row. These are tested on PostgreSQL, including 8 parallel writers.
3. **"A rejected invoice keeps its place in the chain" is from ZATCA's guideline, not from this spike.** The sandbox accepts a wrong previous hash, so it cannot confirm the rule. The strict fake in `zatca/fake.py` enforces it and the tests rely on that.
4. **Resending is safe in the sandbox.** Retries resend the identical stored invoice and never sign again. A different answer in production (for example HTTP 409) goes to the `review` status instead of being assumed.

## Not verified

- Production behaviour of the chain, signature and duplicate checks
- Whether invoices must arrive in counter order
- Whether the signature is valid. The sandbox signs with a shared sample certificate that does not match the generated key. A check with ZATCA's own SDK is still to do
