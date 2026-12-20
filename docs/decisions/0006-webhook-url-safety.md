# 6. Webhook URLs are checked before they are called

## Context

Merchants choose the URLs the gateway calls. A hostile merchant could register an internal address (a cloud metadata service, a database port, `localhost`) and use the gateway to reach it.

## Decision

Outside development a webhook URL must use `https`, must not contain a user name or password, and every address its host resolves to must be public (private, loopback, link-local, carrier-grade NAT and IPv4-mapped IPv6 addresses are refused). The check runs when the endpoint is created and again before every delivery. Redirects are not followed. `WEBHOOK_ALLOW_INSECURE=1`, on by default only when `DJANGO_DEBUG=1`, allows `http` and localhost so a receiver on a laptop works.

## Consequences

- Known gap: the host name is resolved for the check and again when the connection is made, so a hostile DNS server could answer differently the second time. Closing it needs connecting to the checked address itself.
- A merchant on a private network cannot receive webhooks and has to poll `GET /v1/invoices`.
- The response body of a webhook call is never stored or returned, so the gateway cannot be used to read internal pages.
