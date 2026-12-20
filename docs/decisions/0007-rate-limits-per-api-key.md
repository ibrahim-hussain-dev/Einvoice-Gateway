# 7. Rate limits per API key, counted in Redis, failing open

## Context

One client with a bug (a retry loop, a script run twice) can send thousands of requests a minute. Each invoice write takes a database lock and a chain slot, so one noisy key could slow every other unit. The limit has to be shared by all gunicorn workers, or each worker would allow its own full budget.

## Decision

Each API key has two budgets per minute: reads (`GET`, 600 by default) and writes (everything else, 60). The counter lives in the Django cache, which is Redis in the container stack (`CACHE_URL`). Each request does `INCR` on a key named after the hash of the API key, the scope and the current minute, so the count is atomic across workers. A request over budget gets `429`, the usual error body with code `throttled`, and `Retry-After` set to the whole seconds left in the minute (never 0). Responses carry `X-RateLimit-Limit`, `-Remaining` and `-Reset`. Setting a limit to 0 turns it off. A request that fails authentication is not counted.

If the cache cannot be reached, the request goes through and a warning is logged. A system check warns when the limits are on, `DEBUG` is off and no shared cache is configured.

## Consequences

- Measured with 3 gunicorn workers and a limit of 10 writes a minute, 40 requests in a burst: 28 passed with a per-process counter, exactly 10 with the Redis counter.
- Fixed windows are simple and cheap, but a client can use its budget at the end of one minute and again at the start of the next, up to twice the limit in a short burst. A sliding window would remove that at the cost of two counters per request. Not needed at this size.
- Failing open means a Redis outage removes the limit instead of the service. For an invoicing API that is the safer failure. It also means the limit is protection against mistakes, not a security boundary.
- An idempotent replay counts as a request, like any other.
- The limit is per key, not per unit. A unit with several keys has several budgets.
