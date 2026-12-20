import logging
import os
from datetime import timedelta
from unittest import mock, skipUnless

from django.test import TestCase, override_settings
from django.utils import timezone
from prometheus_client import REGISTRY
from prometheus_client.parser import text_string_to_metric_families
from rest_framework.test import APIClient

from invoices.models import Invoice
from invoices.services import issue_invoice
from tests.helpers import make_unit, payload, with_key
from units.models import ApiKey
from webhooks.models import WebhookDelivery, WebhookEndpoint
from zatca.fake import FakeAdapter

TOKEN = "test-metrics-token"
S = Invoice.Status


def scrape(client, token=TOKEN):
    headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"} if token else {}
    return client.get("/metrics", **headers)


def samples(response):
    """{(metric name, sorted labels): value} for every sample in a /metrics response."""
    found = {}
    for family in text_string_to_metric_families(response.content.decode()):
        for s in family.samples:
            found[(s.name, tuple(sorted(s.labels.items())))] = s.value
    return found


def value(found, name, **labels):
    return found.get((name, tuple(sorted(labels.items()))))


@with_key
@override_settings(METRICS_TOKEN=TOKEN, ZATCA_ADAPTER="zatca.fake.FakeAdapter", CELERY_BROKER_URL="redis://127.0.0.1:1/0")
class MetricsTests(TestCase):
    def setUp(self):
        # Most tests have no Redis to read the queue from. Keep their expected warnings out of the test output.
        # (assertLogs still sees them in the tests that look for them.)
        logger = logging.getLogger("api.metrics")
        level = logger.level
        logger.setLevel(logging.CRITICAL + 1)
        self.addCleanup(logger.setLevel, level)
        self.http = APIClient()
        self.unit = make_unit("M")
        _, self.raw = ApiKey.create_for(self.unit, "k")
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.raw}"}

    def issue(self, n):
        invoice, _ = issue_invoice(self.unit, f"key-{n}", payload(f"M-{n}"), adapter=FakeAdapter(), dispatch=False)
        return invoice

    def counter(self, method, route, status):
        return REGISTRY.get_sample_value("gateway_http_requests_total", {"method": method, "route": route, "status": status}) or 0

    # ---- who can read it

    def test_without_a_token_setting_the_endpoint_does_not_exist(self):
        with override_settings(METRICS_TOKEN=""):
            self.assertEqual(scrape(self.http).status_code, 404)
            self.assertEqual(scrape(self.http, token="anything").status_code, 404)

    def test_a_missing_or_wrong_token_gets_401_and_no_data(self):
        for token in (None, "wrong", TOKEN + "x", TOKEN[:-1], "x" * 500):
            response = scrape(self.http, token=token)
            self.assertEqual(response.status_code, 401, token)
            self.assertNotIn(b"gateway_", response.content)
            self.assertEqual(response["WWW-Authenticate"], 'Bearer realm="metrics"')

    def test_an_api_key_is_not_a_metrics_token(self):
        self.assertEqual(scrape(self.http, token=self.raw).status_code, 401)

    def test_only_get_is_allowed(self):
        self.assertEqual(self.http.post("/metrics", HTTP_AUTHORIZATION=f"Bearer {TOKEN}").status_code, 405)

    def test_the_right_token_gets_prometheus_text(self):
        response = scrape(self.http)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/plain; version="), response["Content-Type"])
        names = {name for name, _ in samples(response)}
        for expected in ("gateway_invoices", "gateway_oldest_unreported_invoice_age_seconds", "gateway_webhook_deliveries",
                         "gateway_webhook_oldest_overdue_seconds", "gateway_collector_up"):
            self.assertIn(expected, names)

    # ---- business gauges come from the database

    def test_every_status_is_reported_even_when_it_is_zero(self):
        found = samples(scrape(self.http))
        for status in S.values:
            self.assertEqual(value(found, "gateway_invoices", status=status), 0, status)
        for status in WebhookDelivery.Status.values:
            self.assertEqual(value(found, "gateway_webhook_deliveries", status=status), 0, status)

    def test_invoices_are_counted_per_status(self):
        invoices = [self.issue(n) for n in range(1, 6)]
        Invoice.objects.filter(pk=invoices[0].pk).update(status=S.REPORTED)
        Invoice.objects.filter(pk=invoices[1].pk).update(status=S.REPORTED)
        Invoice.objects.filter(pk=invoices[2].pk).update(status=S.REVIEW)
        Invoice.objects.filter(pk=invoices[3].pk).update(status=S.RETRYING)
        found = samples(scrape(self.http))
        self.assertEqual(value(found, "gateway_invoices", status="reported"), 2)
        self.assertEqual(value(found, "gateway_invoices", status="review"), 1)
        self.assertEqual(value(found, "gateway_invoices", status="retrying"), 1)
        self.assertEqual(value(found, "gateway_invoices", status="pending"), 1)
        self.assertEqual(value(found, "gateway_invoices", status="blocked"), 0)

    def test_the_oldest_waiting_invoice_counts_pending_and_retrying_only(self):
        waiting, retrying, reported = self.issue(1), self.issue(2), self.issue(3)
        long_ago = timezone.now() - timedelta(seconds=5000)
        Invoice.objects.filter(pk=reported.pk).update(status=S.REPORTED, created_at=long_ago - timedelta(days=3))
        Invoice.objects.filter(pk=retrying.pk).update(status=S.RETRYING, created_at=long_ago)
        Invoice.objects.filter(pk=waiting.pk).update(created_at=timezone.now() - timedelta(seconds=60))
        age = value(samples(scrape(self.http)), "gateway_oldest_unreported_invoice_age_seconds")
        self.assertTrue(5000 <= age < 5060, age)  # the retrying one, not the old reported one

    def test_the_age_is_zero_when_nothing_is_waiting(self):
        invoice = self.issue(1)
        Invoice.objects.filter(pk=invoice.pk).update(status=S.REPORTED)
        self.assertEqual(value(samples(scrape(self.http)), "gateway_oldest_unreported_invoice_age_seconds"), 0)

    def test_webhook_backlog_counts_only_messages_that_are_due(self):
        endpoint = WebhookEndpoint.objects.create(unit=self.unit, url="https://example.com/h", secret_encrypted="x")
        now = timezone.now()
        make = lambda status, due: WebhookDelivery.objects.create(endpoint=endpoint, event="ping", payload={}, status=status, next_attempt_at=due)
        make(WebhookDelivery.Status.PENDING, now - timedelta(seconds=700))
        make(WebhookDelivery.Status.PENDING, now + timedelta(hours=1))  # waiting for its retry time, not overdue
        make(WebhookDelivery.Status.DELIVERED, now - timedelta(days=1))
        make(WebhookDelivery.Status.FAILED, now - timedelta(days=1))
        found = samples(scrape(self.http))
        self.assertEqual(value(found, "gateway_webhook_deliveries", status="pending"), 2)
        self.assertEqual(value(found, "gateway_webhook_deliveries", status="delivered"), 1)
        self.assertEqual(value(found, "gateway_webhook_deliveries", status="failed"), 1)
        overdue = value(found, "gateway_webhook_oldest_overdue_seconds")
        self.assertTrue(700 <= overdue < 760, overdue)

    # ---- the parts fail separately

    def test_a_broken_database_read_is_reported_and_does_not_break_the_scrape(self):
        with mock.patch("api.metrics.Invoice") as broken:
            broken.objects.values_list.side_effect = RuntimeError("database is down")
            broken.Status = Invoice.Status
            with self.assertLogs("api.metrics", level="ERROR"):
                response = scrape(self.http)
        self.assertEqual(response.status_code, 200)
        found = samples(response)
        self.assertEqual(value(found, "gateway_collector_up", collector="database"), 0)
        self.assertNotIn("gateway_invoices", {name for name, _ in found})  # no made-up zeros

    def test_an_unreachable_queue_is_reported_and_does_not_break_the_scrape(self):
        with self.assertLogs("api.metrics", level="WARNING"):
            response = scrape(self.http)
        self.assertEqual(response.status_code, 200)
        found = samples(response)
        self.assertEqual(value(found, "gateway_collector_up", collector="queue"), 0)
        self.assertEqual(value(found, "gateway_collector_up", collector="database"), 1)
        self.assertNotIn("gateway_celery_queue_length", {name for name, _ in found})

    # ---- HTTP metrics

    def test_requests_are_counted_by_route_pattern_and_never_by_real_path(self):
        invoice = self.issue(1)
        route = "v1/invoices/<uuid:uuid>"
        before = self.counter("GET", route, "200")
        for _ in range(3):
            self.assertEqual(self.http.get(f"/v1/invoices/{invoice.uuid}", **self.auth).status_code, 200)
        self.assertEqual(self.counter("GET", route, "200") - before, 3)
        body = scrape(self.http).content.decode()
        self.assertNotIn(str(invoice.uuid), body)
        self.assertIn(f'route="{route}"', body)

    def test_status_codes_are_separate_series(self):
        before = {s: self.counter("GET", "v1/invoices", s) for s in ("200", "401", "404")}
        self.http.get("/v1/invoices", **self.auth)
        self.http.get("/v1/invoices", HTTP_AUTHORIZATION="Bearer egw_wrong")
        self.assertEqual(self.counter("GET", "v1/invoices", "200") - before["200"], 1)
        self.assertEqual(self.counter("GET", "v1/invoices", "401") - before["401"], 1)

    def test_unknown_urls_and_methods_cannot_create_endless_labels(self):
        before_unmatched = self.counter("GET", "unmatched", "404")
        before_other = self.counter("other", "v1/invoices", "405") + self.counter("other", "v1/invoices", "401")
        for n in range(5):
            self.http.get(f"/no/such/page/{n}")
        self.http.generic("BREW", "/v1/invoices", **self.auth)
        self.assertEqual(self.counter("GET", "unmatched", "404") - before_unmatched, 5)
        after_other = self.counter("other", "v1/invoices", "405") + self.counter("other", "v1/invoices", "401")
        self.assertEqual(after_other - before_other, 1)
        self.assertNotIn("/no/such/page", scrape(self.http).content.decode())

    def test_a_throttled_request_is_counted_as_429(self):
        before = self.counter("GET", "v1/invoices", "429")
        with override_settings(RATE_LIMIT_READ_PER_MINUTE=1):
            self.http.get("/v1/invoices", **self.auth)
            self.assertEqual(self.http.get("/v1/invoices", **self.auth).status_code, 429)
        self.assertEqual(self.counter("GET", "v1/invoices", "429") - before, 1)

    def test_response_times_are_recorded(self):
        count = lambda: REGISTRY.get_sample_value("gateway_http_request_duration_seconds_count", {"method": "GET", "route": "healthz"}) or 0
        before = count()
        self.http.get("/healthz")
        self.assertEqual(count() - before, 1)

    def test_scraping_does_not_count_itself(self):
        before = REGISTRY.get_sample_value("gateway_http_requests_total", {"method": "GET", "route": "metrics", "status": "200"})
        scrape(self.http)
        scrape(self.http)
        self.assertEqual(REGISTRY.get_sample_value("gateway_http_requests_total", {"method": "GET", "route": "metrics", "status": "200"}), before)


@skipUnless(os.environ.get("TEST_REDIS_URL"), "set TEST_REDIS_URL (a throwaway Redis database, it is flushed) to run this")
@override_settings(METRICS_TOKEN=TOKEN)
class QueueMetricsTests(TestCase):
    def test_the_celery_queue_length_is_read_from_redis(self):
        import redis

        url = os.environ["TEST_REDIS_URL"]
        client = redis.Redis.from_url(url)
        client.flushdb()
        self.addCleanup(client.flushdb)
        client.rpush("celery", "a", "b", "c")
        with override_settings(CELERY_BROKER_URL=url):
            found = samples(scrape(APIClient()))
        self.assertEqual(value(found, "gateway_celery_queue_length"), 3)
        self.assertEqual(value(found, "gateway_collector_up", collector="queue"), 1)
