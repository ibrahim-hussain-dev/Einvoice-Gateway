from django.conf import settings
from django.core.checks import Warning, register


@register()
def rate_limit_cache_is_shared(app_configs, **kwargs):
    """A per-process cache gives every gunicorn worker its own count, so the limit would be several times too high."""
    limited = any(limit > 0 for limit in (settings.RATE_LIMIT_READ_PER_MINUTE, settings.RATE_LIMIT_WRITE_PER_MINUTE, settings.RATE_LIMIT_PDF_PER_MINUTE))
    backend = settings.CACHES["default"]["BACKEND"]
    if limited and not settings.DEBUG and backend.endswith("LocMemCache"):
        return [Warning(
            "Rate limits are counted per process because no shared cache is configured.",
            hint="Set CACHE_URL (for example redis://redis:6379/1) so every worker shares one count.",
            id="api.W001",
        )]
    return []
