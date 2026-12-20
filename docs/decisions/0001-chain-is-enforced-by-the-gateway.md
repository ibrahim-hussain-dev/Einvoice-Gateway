# 1. The gateway enforces the invoice chain, not the sandbox

## Context

Each invoice must carry a counter (ICV) and the hash of the previous invoice (PIH). The sandbox spike ([spike-findings](../spike-findings.md)) sent invoices with a wrong previous hash, a repeated counter and a counter that skipped ahead. The sandbox answered `REPORTED` every time. It rejected only an invoice whose header hash differed from the hash in its QR code.

## Decision

The gateway's database owns the chain. Each unit has one chain-head row that is locked with `SELECT ... FOR UPDATE` while an invoice is signed. The counter always comes from that row, the previous hash always comes from the previous invoice, and PostgreSQL has `unique(unit, icv)` as a last line of defence. The library is told the counter and hash explicitly for every invoice. After signing, the code checks that the signer used them.

## Consequences

- A `REPORTED` answer from the sandbox is not treated as proof that the chain is valid. Tests use a strict fake (`zatca/fake.py`) that enforces the chain the way the ZATCA guideline describes.
- Requests for one unit are processed one at a time at the signing step. This is the price of a gapless chain. Different units do not wait for each other.
- A rejected invoice keeps its place, because the guideline says so. The sandbox cannot confirm this rule, as the spike findings note.
- Not verified: whether production requires invoices to arrive in counter order, and which extra chain checks production runs.
