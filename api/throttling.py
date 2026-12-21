"""Rate limits per API key.

Fixed one-minute windows, counted in the Django cache (Redis in the container stack, so all workers
share the count). A key has three budgets: reads (GET), writes (everything else) and PDFs (a view can ask for its own budget). A request over
budget gets 429 with Retry-After, the number of whole seconds until the window ends.

The limiter fails open: if the cache cannot be reached, the request goes through and a warning is
logged. A cache outage must not stop invoices from being issued.
"""

import logging
import math
import time
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache
from rest_framework.throttling import BaseThrottle

from api.auth import ApiPrincipal

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 60
READ_METHODS = ("GET", "HEAD", "OPTIONS")


@dataclass(frozen=True)
class RateLimitInfo:
    limit: int
    remaining: int
    reset: int  # whole seconds until the window ends


def _now() -> float:
    return time.time()


def increment(key: str) -> int:
    """Add one to the counter for this window and return the new value. Atomic in Redis (INCR)."""
    cache.add(key, 0, WINDOW_SECONDS + 5)  # creates the counter if this is the first request; does nothing otherwise
    try:
        return cache.incr(key)
    except ValueError:
        # The counter expired between add and incr. Start it again.
        cache.add(key, 0, WINDOW_SECONDS + 5)
        return cache.incr(key)


class ApiKeyRateThrottle(BaseThrottle):
    def allow_request(self, request, view):
        self._wait = None
        principal = request.user
        if not isinstance(principal, ApiPrincipal):
            return True  # health checks and the docs have no key to count against

        scope = getattr(view, "rate_limit_scope", None) or ("read" if request.method in READ_METHODS else "write")
        limit = int(getattr(settings, f"RATE_LIMIT_{scope.upper()}_PER_MINUTE"))
        if limit <= 0:
            return True  # 0 turns the limit off

        now = _now()
        window = int(now // WINDOW_SECONDS)
        reset = math.ceil((window + 1) * WINDOW_SECONDS - now)
        # Hash of the key (never the key itself), so counters from different keys never share a name.
        name = f"ratelimit:{principal.api_key.key_hash[:16]}:{scope}:{window}"
        try:
            count = increment(name)
        except Exception as error:  # noqa: BLE001 - any cache failure must let the request through
            logger.warning("Rate limiting skipped because the cache is unavailable: %s: %s", type(error).__name__, error)
            return True

        # The middleware turns this into X-RateLimit-* headers.
        request._request.rate_limit = RateLimitInfo(limit=limit, remaining=max(limit - count, 0), reset=reset)
        if count > limit:
            self._wait = max(reset, 1)
            return False
        return True

    def wait(self):
        return self._wait
