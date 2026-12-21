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

## Week 9: standard invoices and credit and debit notes

Run on 2026-12-21 against the same sandbox with `tools/probe_b2b_sandbox.py`: a new test unit was onboarded, then these documents were sent. The signing library's own checks (not sent) are the last two lines.

| # | Document | Sandbox answer |
| --- | --- | --- |
| 1 | Simplified invoice | `REPORTED`, HTTP 200 |
| 2 | Standard invoice (clearance) | `CLEARED`, HTTP 200. ZATCA's stamped copy differs from the signed XML |
| 2b | The same standard invoice sent again | `CLEARED`, HTTP 200 |
| 3 | Credit note on the standard invoice | `CLEARED` |
| 4 | Debit note on the standard invoice | `CLEARED` |
| 5 | Simplified credit note on the simplified invoice | `REPORTED` |
| 6 | Credit note for an invoice that **does not exist** | `CLEARED` |
| 7 | Credit note for **twice** the invoiced amount | `CLEARED` |
| 8 | Second credit note on the same invoice | `CLEARED` |
| 9 | Standard invoice without a buyer | Refused locally by the library |
| 10 | Credit note without `original_invoice` | Refused locally by the library (`BR-KSA-56`) |

What this means:

1. **Clearance, credit and debit notes work end to end** with the library, and the cleared copy comes back, so the gateway stores and serves it.
2. **The sandbox checks nothing about a note's reference or amount**, as it checked nothing about the chain. The gateway enforces both ([decision 9](decisions/0009-credit-and-debit-notes.md)).
3. Sending a standard invoice twice gives the same answer, so a resend after a timeout is safe in the sandbox, as with reporting. Production is unverified.
4. Everything here is still the sandbox. Production may reject what it accepted.
