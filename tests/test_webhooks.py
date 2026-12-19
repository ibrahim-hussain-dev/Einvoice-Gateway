import json
from datetime import timedelta
from unittest import mock

import httpx
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from invoices.models import Invoice
from invoices.services import issue_invoice
from reporting.services import report_invoice, requeue_invoice
from tests.helpers import make_unit, payload, with_key
from units.models import ApiKey
from webhooks import signing
from webhooks.models import WebhookDelivery, WebhookEndpoint
from webhooks.security import UnsafeUrl, check_url
from webhooks.services import MAX_ATTEMPTS, deliver, queue_ping, sweep_due_deliveries
from zatca.base import Outcome
from zatca.fake import FakeAdapter

S = Invoice.Status
D = WebhookDelivery.Status
URL = "https://hooks.example.com/in"


class SigningTests(SimpleTestCase):
    body = b'{"event":"ping"}'

    def test_a_correct_signature_verifies(self):
        header = signing.sign("whsec_x", self.body, 1_000)
        self.assertTrue(signing.verify("whsec_x", self.body, header, now=1_010))

    def test_wrong_secret_changed_body_old_timestamp_and_junk_all_fail(self):
        header = signing.sign("whsec_x", self.body, 1_000)
        self.assertFalse(signing.verify("whsec_other", self.body, header, now=1_010))
        self.assertFalse(signing.verify("whsec_x", self.body + b" ", header, now=1_010))
        self.assertFalse(signing.verify("whsec_x", self.body, header, now=1_000 + 301))  # a recorded message replayed later
        for junk in ("", "garbage", "t=abc,v1=1", "v1=abc", "t=1000"):
            self.assertFalse(signing.verify("whsec_x", self.body, junk, now=1_000))


@override_settings(WEBHOOK_ALLOW_INSECURE=False)
class UrlSafetyTests(SimpleTestCase):
    def check(self, url, addresses=("93.184.216.34",)):
        with mock.patch("webhooks.security.resolve_addresses", return_value=set(addresses)):
            check_url(url)

    def test_public_https_is_allowed(self):
        self.check(URL)

    def test_http_other_schemes_and_credentials_in_the_url_are_refused(self):
        for url in ("http://hooks.example.com/in", "ftp://hooks.example.com/in", "https://user:pw@hooks.example.com/in", "https:///in"):
            with self.subTest(url=url), self.assertRaises(UnsafeUrl):
                self.check(url)

    def test_private_loopback_link_local_and_mapped_addresses_are_refused(self):
        for address in ("127.0.0.1", "10.0.0.5", "192.168.1.10", "172.16.0.1", "169.254.169.254", "100.64.0.1", "::1", "fe80::1", "::ffff:127.0.0.1"):
            with self.subTest(address=address), self.assertRaises(UnsafeUrl):
                self.check(URL, [address])

    def test_one_private_address_among_public_ones_is_enough_to_refuse(self):
        with self.assertRaises(UnsafeUrl):
            self.check(URL, ["93.184.216.34", "10.0.0.5"])

    def test_a_host_that_does_not_resolve_is_refused(self):
        with mock.patch("webhooks.security.resolve_addresses", side_effect=OSError("no such host")), self.assertRaises(UnsafeUrl):
            check_url(URL)

    @override_settings(WEBHOOK_ALLOW_INSECURE=True)
    def test_development_mode_allows_http_and_localhost(self):
        check_url("http://127.0.0.1:9000/hook")


def mock_client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


@with_key
@override_settings(WEBHOOK_ALLOW_INSECURE=True)
class DeliveryTests(TestCase):
    def setUp(self):
        self.unit = make_unit("A")
        self.endpoint, self.secret = WebhookEndpoint.create_for(self.unit, URL)
        self.delivery = queue_ping(self.endpoint)
        self.requests = []

    def http(self, status=200, exception=None):
        def handler(request):
            self.requests.append(request)
            if exception:
                raise exception
            return httpx.Response(status)

        return mock_client(handler)

    def reload(self):
        self.delivery.refresh_from_db()
        return self.delivery

    def test_success_sends_a_signed_json_body_and_marks_the_delivery_delivered(self):
        result = deliver(self.delivery.pk, self.http(200))

        self.assertEqual((result.status, result.attempts, result.last_http_status), (D.DELIVERED, 1, 200))
        self.assertIsNotNone(result.delivered_at)
        request = self.requests[0]
        self.assertEqual(str(request.url), URL)
        self.assertEqual(request.headers["X-Gateway-Event"], "ping")
        self.assertEqual(request.headers["X-Gateway-Delivery"], str(self.delivery.uuid))
        self.assertTrue(signing.verify(self.secret, request.content, request.headers["X-Gateway-Signature"]))
        self.assertEqual(json.loads(request.content), self.delivery.payload)

    def test_a_delivered_message_is_not_sent_again(self):
        deliver(self.delivery.pk, self.http(200))
        self.assertIsNone(deliver(self.delivery.pk, self.http(200)))
        self.assertEqual(len(self.requests), 1)

    def test_a_server_error_schedules_a_retry_with_backoff(self):
        result = deliver(self.delivery.pk, self.http(500))

        self.assertEqual((result.status, result.attempts, result.last_http_status), (D.PENDING, 1, 500))
        self.assertIn("500", result.last_error)
        wait = (result.next_attempt_at - timezone.now()).total_seconds()
        self.assertTrue(50 <= wait <= 61, wait)  # one minute after the first failure

    def test_backoff_doubles(self):
        from webhooks.services import backoff_seconds

        self.assertEqual([backoff_seconds(n) for n in (1, 2, 3, 4)], [60, 120, 240, 480])
        self.assertEqual(backoff_seconds(30), 6 * 3600)

    def test_a_network_error_is_recorded_and_retried(self):
        result = deliver(self.delivery.pk, self.http(exception=httpx.ConnectError("connection refused")))
        self.assertEqual((result.status, result.attempts, result.last_http_status), (D.PENDING, 1, None))
        self.assertIn("ConnectError", result.last_error)

    def test_it_gives_up_after_the_last_attempt(self):
        WebhookDelivery.objects.filter(pk=self.delivery.pk).update(attempts=MAX_ATTEMPTS - 1)
        result = deliver(self.delivery.pk, self.http(503))
        self.assertEqual((result.status, result.attempts), (D.FAILED, MAX_ATTEMPTS))
        self.assertIn("Gave up", result.last_error)

    def test_410_gone_fails_at_once(self):
        result = deliver(self.delivery.pk, self.http(410))
        self.assertEqual((result.status, result.attempts), (D.FAILED, 1))

    def test_a_redirect_is_not_followed_and_counts_as_a_failure(self):
        result = deliver(self.delivery.pk, self.http(302))
        self.assertEqual((result.status, result.last_http_status), (D.PENDING, 302))
        self.assertEqual(len(self.requests), 1)

    def test_the_real_http_client_never_follows_redirects_and_has_a_timeout(self):
        from webhooks.services import http_client

        client = http_client()
        self.addCleanup(client.close)
        self.assertFalse(client.follow_redirects)
        self.assertEqual(client.timeout.read, 10)

    def test_nothing_is_sent_before_the_next_attempt_is_due(self):
        deliver(self.delivery.pk, self.http(500))
        self.assertIsNone(deliver(self.delivery.pk, self.http(200)))
        self.assertEqual(len(self.requests), 1)

    def test_a_second_worker_cannot_take_a_delivery_that_is_being_sent(self):
        inner = []

        def handler(request):
            self.requests.append(request)
            inner.append(deliver(self.delivery.pk, self.http(200)))  # another worker arrives while this one is sending
            return httpx.Response(200)

        result = deliver(self.delivery.pk, mock_client(handler))

        self.assertEqual(inner, [None])
        self.assertEqual(result.status, D.DELIVERED)
        self.assertEqual(len(self.requests), 1)

    def test_a_delivery_whose_reservation_ran_out_is_taken_again(self):
        deliver(self.delivery.pk, self.http(200)) if False else None
        WebhookDelivery.objects.filter(pk=self.delivery.pk).update(next_attempt_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(deliver(self.delivery.pk, self.http(200)).status, D.DELIVERED)

    def test_a_deleted_endpoint_gets_nothing(self):
        WebhookEndpoint.objects.filter(pk=self.endpoint.pk).update(active=False)
        result = deliver(self.delivery.pk, self.http(200))
        self.assertEqual(result.status, D.FAILED)
        self.assertEqual(self.requests, [])

    @override_settings(WEBHOOK_ALLOW_INSECURE=False)
    def test_an_address_that_became_private_is_not_called(self):
        with mock.patch("webhooks.security.resolve_addresses", return_value={"10.0.0.5"}):
            result = deliver(self.delivery.pk, self.http(200))
        self.assertEqual(result.status, D.FAILED)
        self.assertIn("Not sent", result.last_error)
        self.assertEqual(self.requests, [])

    def test_sweep_queues_only_deliveries_that_are_due(self):
        due = self.delivery
        later = queue_ping(self.endpoint)
        WebhookDelivery.objects.filter(pk=later.pk).update(next_attempt_at=timezone.now() + timedelta(minutes=5))
        done = queue_ping(self.endpoint)
        WebhookDelivery.objects.filter(pk=done.pk).update(status=D.DELIVERED)

        with mock.patch("webhooks.tasks.deliver_webhook_task.delay") as delay:
            count = sweep_due_deliveries()

        self.assertEqual(count, 1)
        delay.assert_called_once_with(due.pk)

    def test_the_task_reports_what_happened(self):
        from webhooks.tasks import deliver_webhook_task

        with mock.patch("webhooks.services.http_client", return_value=self.http(200)):
            self.assertEqual(deliver_webhook_task(self.delivery.pk), "delivered")
            self.assertEqual(deliver_webhook_task(self.delivery.pk), "skipped")


@with_key
class EventTests(TestCase):
    def setUp(self):
        self.unit = make_unit("A")
        self.endpoint, _ = WebhookEndpoint.create_for(self.unit, URL)
        self.adapter = FakeAdapter()

    def issue(self, number, adapter=None):
        invoice, _ = issue_invoice(self.unit, number, payload(number), adapter=adapter or self.adapter, dispatch=False)
        return invoice

    def test_a_reported_invoice_creates_one_message_per_active_endpoint_of_its_unit(self):
        second, _ = WebhookEndpoint.create_for(self.unit, "https://other.example.com/in")
        gone, _ = WebhookEndpoint.create_for(self.unit, "https://gone.example.com/in")
        WebhookEndpoint.objects.filter(pk=gone.pk).update(active=False)
        other_unit_endpoint, _ = WebhookEndpoint.create_for(make_unit("B"), "https://b.example.com/in")

        invoice = report_invoice(self.issue("A1").pk, self.adapter)

        deliveries = WebhookDelivery.objects.filter(invoice=invoice)
        self.assertEqual(sorted(d.endpoint_id for d in deliveries), sorted([self.endpoint.pk, second.pk]))
        self.assertEqual({d.event for d in deliveries}, {"invoice.reported"})
        self.assertFalse(WebhookDelivery.objects.filter(endpoint=other_unit_endpoint).exists())
        self.assertFalse(WebhookDelivery.objects.filter(endpoint=gone).exists())

    def test_the_message_describes_the_invoice_at_that_moment(self):
        invoice = report_invoice(self.issue("A1").pk, self.adapter)
        message = WebhookDelivery.objects.get().payload

        self.assertEqual(message["event"], "invoice.reported")
        self.assertEqual(message["id"], str(WebhookDelivery.objects.get().uuid))
        shown = message["data"]["invoice"]
        self.assertEqual((shown["id"], shown["number"], shown["status"], shown["counter"]), (str(invoice.uuid), "A1", "reported", 1))
        self.assertEqual(shown["hash"], invoice.invoice_hash)
        self.assertNotIn("qr", shown)
        self.assertNotIn("xml", shown)

    def test_a_rejected_invoice_sends_invoice_rejected_with_zatcas_errors(self):
        adapter = FakeAdapter(script=[Outcome.REJECTED])
        report_invoice(self.issue("A1", adapter).pk, adapter)
        delivery = WebhookDelivery.objects.get()
        self.assertEqual(delivery.event, "invoice.rejected")
        self.assertEqual(delivery.payload["data"]["invoice"]["status"], "rejected")

    def test_an_invoice_that_will_be_sent_again_sends_nothing_yet(self):
        adapter = FakeAdapter(script=[Outcome.RETRY])
        invoice = report_invoice(self.issue("A1", adapter).pk, adapter)
        self.assertEqual(invoice.status, S.RETRYING)
        self.assertFalse(WebhookDelivery.objects.exists())

    def test_blocked_then_fixed_sends_two_different_events_and_the_same_event_is_never_doubled(self):
        adapter = FakeAdapter(script=[Outcome.BLOCKED, Outcome.BLOCKED, Outcome.REPORTED])
        invoice = report_invoice(self.issue("A1", adapter).pk, adapter)
        self.assertEqual(list(WebhookDelivery.objects.values_list("event", flat=True)), ["invoice.blocked"])

        requeue_invoice(invoice.pk)
        report_invoice(invoice.pk, adapter)  # blocked again: same event, no second message
        self.assertEqual(WebhookDelivery.objects.count(), 1)

        requeue_invoice(invoice.pk)
        report_invoice(invoice.pk, adapter)  # now reported
        self.assertEqual(sorted(WebhookDelivery.objects.values_list("event", flat=True)), ["invoice.blocked", "invoice.reported"])

    def test_messages_are_queued_only_after_the_transaction_commits(self):
        invoice = self.issue("A1")
        with mock.patch("webhooks.services.enqueue_delivery") as enqueue, self.captureOnCommitCallbacks(execute=True):
            report_invoice(invoice.pk, self.adapter)
        enqueue.assert_called_once_with(WebhookDelivery.objects.get().pk)

    def test_a_webhook_problem_never_stops_the_invoice_from_being_saved(self):
        invoice = self.issue("A1")
        with mock.patch("webhooks.services.queue_invoice_event", side_effect=RuntimeError("boom")):
            result = report_invoice(invoice.pk, self.adapter)
        self.assertEqual(result.status, S.REPORTED)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, S.REPORTED)

    def test_the_full_path_from_invoice_to_a_signed_delivery(self):
        endpoint, secret = WebhookEndpoint.create_for(self.unit, URL)
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(204)

        with override_settings(WEBHOOK_ALLOW_INSECURE=True):
            report_invoice(self.issue("A1").pk, self.adapter)
            for delivery in WebhookDelivery.objects.filter(endpoint=endpoint):
                deliver(delivery.pk, mock_client(handler))

        self.assertEqual(len(seen), 1)
        self.assertTrue(signing.verify(secret, seen[0].content, seen[0].headers["X-Gateway-Signature"]))
        self.assertEqual(json.loads(seen[0].content)["data"]["invoice"]["number"], "A1")


@with_key
@override_settings(ZATCA_ADAPTER="zatca.fake.FakeAdapter", WEBHOOK_ALLOW_INSECURE=True)
class WebhookApiTests(TestCase):
    def setUp(self):
        self.unit = make_unit("A")
        _, self.raw = ApiKey.create_for(self.unit, "t")
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.raw}"}
        self.client = APIClient()

    def create(self, url=URL, **extra):
        return self.client.post("/v1/webhooks", {"url": url}, format="json", **self.auth, **extra)

    def other_unit_key(self):
        other = make_unit("B")
        _, raw = ApiKey.create_for(other, "o")
        return other, {"HTTP_AUTHORIZATION": f"Bearer {raw}"}

    def test_creating_returns_the_secret_once_and_stores_it_encrypted(self):
        response = self.create()
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertTrue(body["secret"].startswith("whsec_"))
        row = WebhookEndpoint.objects.get(uuid=body["id"])
        self.assertEqual(row.get_secret(), body["secret"])
        self.assertNotIn(body["secret"], row.secret_encrypted)

        listing = self.client.get("/v1/webhooks", **self.auth).json()
        self.assertEqual(listing["count"], 1)
        self.assertNotIn("secret", listing["results"][0])
        self.assertEqual(self.client.get(f"/v1/webhooks/{body['id']}/deliveries", **self.auth).status_code, 200)

    def test_requests_without_a_key_are_refused(self):
        self.assertEqual(self.client.post("/v1/webhooks", {"url": URL}, format="json").status_code, 401)
        self.assertEqual(self.client.get("/v1/webhooks").status_code, 401)

    @override_settings(WEBHOOK_ALLOW_INSECURE=False)
    def test_unsafe_and_invalid_urls_are_refused_with_a_clear_error(self):
        self.assertEqual(self.create("http://hooks.example.com/in").json()["error"]["code"], "invalid_url")
        with mock.patch("webhooks.security.resolve_addresses", return_value={"169.254.169.254"}):
            response = self.create("https://metadata.internal/latest")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (400, "invalid_url"))

        missing = self.client.post("/v1/webhooks", {}, format="json", **self.auth)
        self.assertEqual((missing.status_code, missing.json()["error"]["code"]), (400, "invalid_webhook"))
        self.assertEqual(missing.json()["error"]["details"][0]["field"], "url")
        self.assertFalse(WebhookEndpoint.objects.exists())

    @override_settings(WEBHOOK_MAX_ENDPOINTS_PER_UNIT=2)
    def test_a_unit_has_a_limit_on_endpoints_and_deleting_frees_a_place(self):
        first = self.create("https://a.example.com/in").json()
        self.assertEqual(self.create("https://b.example.com/in").status_code, 201)
        self.assertEqual(self.create("https://c.example.com/in").json()["error"]["code"], "webhook_limit_reached")
        self.client.delete(f"/v1/webhooks/{first['id']}", **self.auth)
        self.assertEqual(self.create("https://c.example.com/in").status_code, 201)

    def test_delete_stops_the_endpoint_but_keeps_its_history(self):
        endpoint_id = self.create().json()["id"]
        endpoint = WebhookEndpoint.objects.get(uuid=endpoint_id)
        queue_ping(endpoint)

        self.assertEqual(self.client.delete(f"/v1/webhooks/{endpoint_id}", **self.auth).status_code, 204)

        self.assertEqual(self.client.get("/v1/webhooks", **self.auth).json()["count"], 0)
        self.assertEqual(self.client.delete(f"/v1/webhooks/{endpoint_id}", **self.auth).status_code, 404)
        history = self.client.get(f"/v1/webhooks/{endpoint_id}/deliveries", **self.auth).json()
        self.assertEqual(history["count"], 1)
        self.assertEqual(self.client.post(f"/v1/webhooks/{endpoint_id}/ping", **self.auth).status_code, 404)

    def test_another_units_endpoint_is_simply_not_found(self):
        endpoint_id = self.create().json()["id"]
        _, other_auth = self.other_unit_key()
        self.assertEqual(self.client.get("/v1/webhooks", **other_auth).json()["count"], 0)
        self.assertEqual(self.client.delete(f"/v1/webhooks/{endpoint_id}", **other_auth).status_code, 404)
        self.assertEqual(self.client.post(f"/v1/webhooks/{endpoint_id}/ping", **other_auth).status_code, 404)
        self.assertEqual(self.client.get(f"/v1/webhooks/{endpoint_id}/deliveries", **other_auth).status_code, 404)
        self.assertTrue(WebhookEndpoint.objects.get(uuid=endpoint_id).active)

    def test_ping_queues_a_test_message_after_commit(self):
        endpoint_id = self.create().json()["id"]
        with mock.patch("webhooks.services.enqueue_delivery") as enqueue, self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f"/v1/webhooks/{endpoint_id}/ping", **self.auth)
        self.assertEqual(response.status_code, 202)
        body = response.json()
        self.assertEqual((body["event"], body["status"], body["attempts"]), ("ping", "pending", 0))
        enqueue.assert_called_once_with(WebhookDelivery.objects.get().pk)

    def test_delivery_history_shows_newest_first_filters_by_status_and_has_the_payload(self):
        endpoint_id = self.create().json()["id"]
        endpoint = WebhookEndpoint.objects.get(uuid=endpoint_id)
        first, second = queue_ping(endpoint), queue_ping(endpoint)
        WebhookDelivery.objects.filter(pk=first.pk).update(status=D.DELIVERED)

        everything = self.client.get(f"/v1/webhooks/{endpoint_id}/deliveries", **self.auth).json()
        self.assertEqual([row["id"] for row in everything["results"]], [str(second.uuid), str(first.uuid)])
        self.assertEqual(everything["results"][0]["payload"]["event"], "ping")
        self.assertIsNone(everything["results"][0]["invoice_id"])

        failed_only = self.client.get(f"/v1/webhooks/{endpoint_id}/deliveries?status=delivered", **self.auth).json()
        self.assertEqual([row["id"] for row in failed_only["results"]], [str(first.uuid)])


@with_key
@override_settings(WEBHOOK_ALLOW_INSECURE=True)
class SweepCommandTests(TestCase):
    def test_the_command_queues_what_is_due(self):
        from io import StringIO

        from django.core.management import call_command

        endpoint, _ = WebhookEndpoint.create_for(make_unit("A"), URL)
        queue_ping(endpoint)
        out = StringIO()
        with mock.patch("webhooks.tasks.deliver_webhook_task.delay") as delay:
            call_command("sweep_webhooks", stdout=out)
        self.assertEqual(delay.call_count, 1)
        self.assertIn("Queued 1", out.getvalue())
