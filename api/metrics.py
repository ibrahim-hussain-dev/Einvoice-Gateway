"""Prometheus metrics.

Two kinds, on purpose:

* HTTP metrics (requests, latency) are counted inside each gunicorn worker. With several workers
  prometheus_client writes them to files in PROMETHEUS_MULTIPROC_DIR and the /metrics view adds
  them up, so a scrape sees the whole service whichever worker answers it.
* Business metrics (invoices per status, how long the oldest invoice has waited, webhook backlog,
  Celery queue length) are read from the database and Redis when /metrics is called. They are
  always right, even after a restart, and they need nothing from the Celery workers.

/metrics needs the token in METRICS_TOKEN. With no token set it does not exist (404).
"""

import hmac
import logging
import os
import time

from django.conf import settings
from django.db.models import Count, Min
from django.http import HttpResponse, HttpResponseNotAllowed, HttpResponseNotFound
from django.utils import timezone
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, CollectorRegistry, Counter, Histogram, generate_latest, multiprocess
from prometheus_client.core import GaugeMetricFamily

from invoices.models import Invoice
from webhooks.models import WebhookDelivery

logger = logging.getLogger(__name__)

KNOWN_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
CELERY_QUEUE = "celery"  # the default queue name Celery uses

HTTP_REQUESTS = Counter(
    "gateway_http_requests_total", "HTTP requests handled, by route pattern and status code.", ["method", "route", "status"]
)
HTTP_DURATION = Histogram(
    "gateway_http_request_duration_seconds", "Time to answer an HTTP request.", ["method", "route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)


class MetricsMiddleware:
    """Counts requests and times them. The label is the URL pattern (v1/invoices/<uuid:uuid>), never the
    real path, so ids and random URLs cannot create endless label values."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        started = time.perf_counter()
        response = self.get_response(request)
        match = request.resolver_match
        route = match.route if match else "unmatched"
        if route != "metrics":
            method = request.method if request.method in KNOWN_METHODS else "other"
            HTTP_REQUESTS.labels(method, route, str(response.status_code)).inc()
            HTTP_DURATION.labels(method, route).observe(time.perf_counter() - started)
        return response


class GatewayCollector:
    """Reads the state of the system when /metrics is called."""

    def collect(self):
        yield from self._database()
        yield from self._queue()

    def _database(self):
        up = GaugeMetricFamily("gateway_collector_up", "1 if this part of the metrics could be read.", labels=["collector"])
        invoices = GaugeMetricFamily("gateway_invoices", "Invoices by status.", labels=["status"])
        oldest = GaugeMetricFamily(
            "gateway_oldest_unreported_invoice_age_seconds", "Age of the oldest invoice that is still pending or retrying (0 if none)."
        )
        deliveries = GaugeMetricFamily("gateway_webhook_deliveries", "Webhook messages by status.", labels=["status"])
        overdue = GaugeMetricFamily(
            "gateway_webhook_oldest_overdue_seconds", "How long the most overdue pending webhook message has been due (0 if none)."
        )
        try:
            counts = dict(Invoice.objects.values_list("status").annotate(n=Count("id")))
            for status in Invoice.Status.values:
                invoices.add_metric([status], counts.get(status, 0))
            now = timezone.now()
            first = Invoice.objects.filter(status__in=[Invoice.Status.PENDING, Invoice.Status.RETRYING]).aggregate(t=Min("created_at"))["t"]
            oldest.add_metric([], max((now - first).total_seconds(), 0) if first else 0)

            dcounts = dict(WebhookDelivery.objects.values_list("status").annotate(n=Count("id")))
            for status in WebhookDelivery.Status.values:
                deliveries.add_metric([status], dcounts.get(status, 0))
            due = WebhookDelivery.objects.filter(status=WebhookDelivery.Status.PENDING, next_attempt_at__lte=now).aggregate(t=Min("next_attempt_at"))["t"]
            overdue.add_metric([], max((now - due).total_seconds(), 0) if due else 0)
            up.add_metric(["database"], 1)
            yield from (invoices, oldest, deliveries, overdue)
        except Exception:  # noqa: BLE001 - a broken database must show up as collector_up 0, not as a failed scrape
            logger.exception("Could not read the database for /metrics")
            up.add_metric(["database"], 0)
        yield up

    def _queue(self):
        up = GaugeMetricFamily("gateway_collector_up", "1 if this part of the metrics could be read.", labels=["collector"])
        length = GaugeMetricFamily("gateway_celery_queue_length", "Tasks waiting in the Celery queue in Redis.")
        try:
            import redis

            client = redis.Redis.from_url(settings.CELERY_BROKER_URL, socket_timeout=1, socket_connect_timeout=1)
            length.add_metric([], client.llen(CELERY_QUEUE))
            up.add_metric(["queue"], 1)
            yield length
        except Exception as error:  # noqa: BLE001
            logger.warning("Could not read the Celery queue for /metrics: %s: %s", type(error).__name__, error)
            up.add_metric(["queue"], 0)
        yield up


def _http_registry():
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        return registry
    return REGISTRY


def metrics_view(request):
    token = getattr(settings, "METRICS_TOKEN", "")
    if not token:
        return HttpResponseNotFound()  # not switched on
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    header = request.headers.get("Authorization", "")
    supplied = header[7:] if header[:7].lower() == "bearer " else ""
    if not hmac.compare_digest(supplied.encode(), token.encode()):
        response = HttpResponse("Unauthorized\n", status=401, content_type="text/plain")
        response["WWW-Authenticate"] = 'Bearer realm="metrics"'
        return response
    business = CollectorRegistry()
    business.register(GatewayCollector())
    body = generate_latest(_http_registry()) + generate_latest(business)
    return HttpResponse(body, content_type=CONTENT_TYPE_LATEST)
