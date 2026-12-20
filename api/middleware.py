class RateLimitHeadersMiddleware:
    """Adds X-RateLimit-Limit, X-RateLimit-Remaining and X-RateLimit-Reset to responses the limiter counted."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        info = getattr(request, "rate_limit", None)
        if info is not None:
            response["X-RateLimit-Limit"] = str(info.limit)
            response["X-RateLimit-Remaining"] = str(info.remaining)
            response["X-RateLimit-Reset"] = str(info.reset)
        return response
