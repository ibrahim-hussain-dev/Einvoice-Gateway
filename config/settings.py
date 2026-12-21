"""Settings. Everything that differs between machines comes from environment variables or a .env file."""

import os
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


DEBUG = env_bool("DJANGO_DEBUG", False)

_DEV_KEY = "dev-only-insecure-key"
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or _DEV_KEY
if SECRET_KEY == _DEV_KEY and not DEBUG:
    raise ImproperlyConfigured("Set DJANGO_SECRET_KEY, or DJANGO_DEBUG=1 for local development. See .env.example.")

ALLOWED_HOSTS = [h for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h]

INSTALLED_APPS = [
    "rest_framework",
    "drf_spectacular",
    "units",
    "invoices",
    "reporting",
    "webhooks",
    "api",
]

MIDDLEWARE = ["api.metrics.MetricsMiddleware", "api.middleware.RateLimitHeadersMiddleware"]

ROOT_URLCONF = "config.urls"

# Only the API docs page (Swagger UI) uses a template.
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True, "OPTIONS": {}}]

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["api.auth.ApiKeyAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["api.auth.HasApiKey"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "UNAUTHENTICATED_USER": None,
    "EXCEPTION_HANDLER": "api.errors.api_exception_handler",
    "DEFAULT_PAGINATION_CLASS": "api.pagination.InvoicePagination",
    "DEFAULT_THROTTLE_CLASSES": ["api.throttling.ApiKeyRateThrottle"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}

SPECTACULAR_SETTINGS = {
    "TITLE": "einvoice-gateway",
    "DESCRIPTION": "Turns a JSON invoice into a signed ZATCA Phase 2 invoice and reports it. Sandbox only. Each API key is rate limited: reads and writes have separate per-minute budgets, and a request over budget gets 429 with a Retry-After header (seconds).",
    "VERSION": "0.1.0",
    "SERVE_INCLUDE_SCHEMA": False,
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"

# PostgreSQL when POSTGRES_HOST is set, otherwise SQLite so the unit tests can run anywhere.
# The chain locking (SELECT ... FOR UPDATE) only does anything on PostgreSQL.
if os.environ.get("POSTGRES_HOST"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("POSTGRES_DB", "gateway"),
            "USER": os.environ.get("POSTGRES_USER", "gateway"),
            "PASSWORD": os.environ.get("POSTGRES_PASSWORD", ""),
            "HOST": os.environ["POSTGRES_HOST"],
            "PORT": os.environ.get("POSTGRES_PORT", "5432"),
        }
    }
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}

# Key that encrypts each unit's ZATCA private key and secret in the database.
CREDENTIALS_ENCRYPTION_KEY = os.environ.get("CREDENTIALS_ENCRYPTION_KEY", "")

# Which class talks to ZATCA. This project only ever uses the sandbox.
ZATCA_ADAPTER = os.environ.get("ZATCA_ADAPTER", "zatca.library.LibraryAdapter")
ZATCA_ENVIRONMENT = os.environ.get("ZATCA_ENVIRONMENT", "sandbox")

CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", "redis://localhost:6379/0")
CELERY_TASK_ALWAYS_EAGER = env_bool("CELERY_TASK_ALWAYS_EAGER", False)
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_TIMEZONE = "UTC"
CELERY_BEAT_SCHEDULE = {
    "sweep-pending-invoices": {"task": "reporting.tasks.sweep_pending_task", "schedule": 300.0},
    "sweep-webhook-deliveries": {"task": "webhooks.tasks.sweep_deliveries_task", "schedule": 60.0},
}

# Rate limits per API key, per minute. Reads are GET requests, writes are everything else. 0 turns a limit off.
RATE_LIMIT_READ_PER_MINUTE = int(os.environ.get("RATE_LIMIT_READ_PER_MINUTE", "600"))
RATE_LIMIT_WRITE_PER_MINUTE = int(os.environ.get("RATE_LIMIT_WRITE_PER_MINUTE", "60"))
RATE_LIMIT_PDF_PER_MINUTE = int(os.environ.get("RATE_LIMIT_PDF_PER_MINUTE", "30"))

# Where the rate-limit counters live. Set CACHE_URL (a Redis URL) when running more than one process,
# so every worker shares one count. Without it each process counts on its own, which is fine for development.
CACHE_URL = os.environ.get("CACHE_URL", "")
if CACHE_URL:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": CACHE_URL}}
else:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# The test runner turns DEBUG off, which would print the shared-cache warning on every test run.
if sys.argv[1:2] == ["test"]:
    SILENCED_SYSTEM_CHECKS = ["api.W001"]

# /metrics (Prometheus) needs this token as a Bearer token. With no token set the endpoint does not exist.
METRICS_TOKEN = os.environ.get("METRICS_TOKEN", "")

# Webhooks call URLs that merchants register. Outside development they must be https and public.
WEBHOOK_ALLOW_INSECURE = env_bool("WEBHOOK_ALLOW_INSECURE", DEBUG)
WEBHOOK_MAX_ENDPOINTS_PER_UNIT = 5

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")},
    "loggers": {"httpx": {"level": "WARNING"}, "fontTools": {"level": "WARNING"}},  # drawing a PDF logs every font subset at INFO
}
