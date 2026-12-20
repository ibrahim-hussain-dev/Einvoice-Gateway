# 5. One API key belongs to one unit; there is no tenant model yet

## Context

The [PRD](../PRD.md) planned tenants that own several invoicing units, with a units API. The core of the product is the chain, and the chain belongs to one unit (one ZATCA identity with its own key).

## Decision

For now the unit is the only owner. An API key belongs to exactly one unit and every query is filtered by it. Units are created with management commands (`onboard_sandbox_unit`), not an HTTP endpoint.

## Consequences

- Isolation between units is tested for invoices and webhooks: another unit's resource answers `404`.
- A business with several branches needs one API key per branch. There is no way to see all of them together.
- A tenant layer and a units API can be added above `Unit` without changing the chain code.
- This is a gap against the PRD, listed in its [status section](../PRD.md#17-implementation-status-and-changes-from-the-plan).
