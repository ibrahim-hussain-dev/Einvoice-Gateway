# 9. Credit and debit notes: the gateway checks what ZATCA's sandbox does not

## Context

A credit or debit note adjusts an earlier invoice and names it in its `BillingReference`. The week 9 spike sent ten documents to ZATCA's sandbox (see [spike findings](../spike-findings.md#week-9-standard-invoices-and-credit-and-debit-notes)). It accepted a credit note for an invoice that does not exist, a credit note for twice the invoiced amount, and a second credit note on the same invoice. As with the chain ([decision 1](0001-chain-is-enforced-by-the-gateway.md)), `REPORTED` or `CLEARED` says nothing about whether the reference makes sense.

The signing library already refuses a note with no `original_invoice` (`BR-KSA-56`) or no `reason` (`BR-KSA-17`), and a standard invoice with no buyer or an incomplete buyer address (`BR-KSA-10`).

## Decision

A note is refused before it gets a counter unless all of these hold. They are checked inside the same transaction, while the unit's chain head is locked:

| Rule | Error |
| --- | --- |
| `original_invoice` is the number of an invoice of this unit. Another unit's invoice is "not found", as everywhere else | `400 invalid_original_invoice` |
| The original is an invoice, not another note | `400 invalid_original_invoice` |
| ZATCA has accepted the original (`reported`; for a standard invoice that means cleared) | `409 original_not_reported` |
| For a credit note: the credit notes together do not exceed the invoice plus its debit notes | `409 credit_exceeds_original` |

For the last rule, a credit note ZATCA rejected does not count, and one still waiting for an answer does, because it may be accepted. Equal is allowed. A debit note has no limit of its own and raises the allowance.

The gateway now stores the `total` of every invoice (payable amount including VAT, from the signed document), and for a note its `original` and `reason`. The API shows `total`, `original_invoice` and `reason`. Migration `0002` fills `total` for older rows from their signed XML. A row whose total cannot be read stays empty, and a credit note against it is refused rather than guessed.

## Consequences

- The cap check runs under the lock that already serialises a unit's invoices, so two parallel credit notes cannot both pass by reading the same totals. A test starts 8 at once against a 230.00 invoice: exactly 2 of 115.00 are issued and the 6 refused ones leave no gap in the counters.
- A note cannot be issued the moment its invoice is created. The client has to wait until the invoice is `reported` (the `invoice.reported` webhook says when). Otherwise it gets `409 original_not_reported` and can try again.
- **Not checked.** Whether a note must be of the same type as its invoice (standard or simplified), whether its lines match the original's, a cap on debit notes, and the currency. None of these was verified against ZATCA, and the sandbox would not tell. Production may refuse things the sandbox accepted.
- "A note cannot adjust a note" and the credit cap are the gateway's rules, taken from how credit notes are used, not from a ZATCA rule number. They can be loosened if a real taxpayer needs it.
- The test double (`zatca/fake.py`) computes totals as items plus 15% VAT. A test compares it with the real library so the two cannot drift apart.
