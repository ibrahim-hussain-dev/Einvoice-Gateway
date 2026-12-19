import re
import uuid as uuid_lib
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from invoices.models import Invoice
from tests.helpers import make_unit, payload, with_key
from units.models import ApiKey

S = Invoice.Status


@with_key
@override_settings(ZATCA_ADAPTER="zatca.fake.FakeAdapter")
class ApiTests(TestCase):
    def setUp(self):
        self.unit = make_unit("A")
        self.key_row, self.raw = ApiKey.create_for(self.unit, "test")
        self.client = APIClient()
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.raw}"}

    def post(self, body=None, key="k1", auth=True, **extra):
        headers = dict(self.auth) if auth else {}
        if key is not None:
            headers["HTTP_IDEMPOTENCY_KEY"] = key
        return self.client.post("/v1/invoices", body if body is not None else payload("INV-1"), format="json", **headers, **extra)

    def get(self, path, **extra):
        return self.client.get(path, **self.auth, **extra)

    # ---- authentication

    def test_no_key_bad_key_and_revoked_key_are_refused(self):
        self.assertEqual(self.post(auth=False).status_code, 401)
        self.assertEqual(self.client.get("/v1/invoices", HTTP_AUTHORIZATION="Bearer egw_nope").status_code, 401)
        self.assertEqual(self.client.get("/v1/invoices", HTTP_AUTHORIZATION="Basic abc").status_code, 401)
        self.assertEqual(self.client.get("/v1/invoices", HTTP_AUTHORIZATION="Bearer a b").status_code, 401)
        from django.utils import timezone

        self.key_row.revoked_at = timezone.now()
        self.key_row.save()
        response = self.get("/v1/invoices")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"]["code"], "authentication_failed")
        self.assertIn("Bearer", response["WWW-Authenticate"])

    def test_only_a_hash_of_the_key_is_stored(self):
        self.assertTrue(self.raw.startswith("egw_"))
        self.assertNotIn(self.raw, (self.key_row.key_hash, self.key_row.prefix))
        self.assertEqual(len(self.key_row.key_hash), 64)
        self.assertTrue(self.raw.startswith(self.key_row.prefix))

    def test_create_api_key_command_prints_a_working_key_once(self):
        out = StringIO()
        call_command("create_api_key", "--unit", str(self.unit.pk), "--name", "cli", stdout=out)
        raw = re.search(r"egw_[A-Za-z0-9_-]+", out.getvalue()).group(0)  # the terminal may colour the line
        self.assertEqual(self.client.get("/v1/invoices", HTTP_AUTHORIZATION=f"Bearer {raw}").status_code, 200)

    # ---- issuing

    def test_create_returns_the_signed_invoice_and_queues_it_after_commit(self):
        with mock.patch("invoices.services.enqueue_report") as enqueue, self.captureOnCommitCallbacks(execute=True) as callbacks:
            response = self.post()
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual((body["status"], body["counter"], body["number"]), ("pending", 1, "INV-1"))
        self.assertNotIn("xml", body)
        self.assertEqual(len(callbacks), 1)
        enqueue.assert_called_once_with(Invoice.objects.get().pk)

    def test_same_key_and_body_replays_the_same_invoice(self):
        first = self.post()
        again = self.post()
        self.assertEqual((first.status_code, again.status_code), (201, 200))
        self.assertEqual(first.json()["id"], again.json()["id"])
        self.assertEqual(again["Idempotent-Replayed"], "true")
        self.assertEqual(Invoice.objects.count(), 1)

    def test_same_key_with_another_body_is_a_conflict(self):
        self.post()
        response = self.post(payload("INV-1", discount=5))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "idempotency_key_reused")

    def test_duplicate_number_with_a_new_key_is_a_conflict(self):
        self.post()
        response = self.post(key="k2")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "duplicate_invoice_number")

    def test_missing_idempotency_key(self):
        response = self.post(key=None)
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (400, "idempotency_key_required"))

    def test_invalid_invoices_are_explained_and_cost_no_counter(self):
        bad = self.post({"type": "simplified", "number": "X", "items": []}, key="bad")
        self.assertEqual((bad.status_code, bad.json()["error"]["code"]), (400, "invalid_invoice"))
        self.assertTrue(bad.json()["error"]["details"])
        chain = self.post({**payload("Y"), "icv": 9}, key="chain")
        self.assertEqual(chain.status_code, 400)
        not_an_object = self.client.post("/v1/invoices", [1, 2], format="json", HTTP_IDEMPOTENCY_KEY="z", **self.auth)
        self.assertEqual(not_an_object.status_code, 400)
        self.assertEqual(self.post().json()["counter"], 1)

    def test_only_json_is_accepted(self):
        response = self.client.post("/v1/invoices", "number=1", content_type="text/plain", HTTP_IDEMPOTENCY_KEY="t", **self.auth)
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (415, "unsupported_media_type"))

    # ---- reading

    def test_detail_list_and_filter(self):
        ids = [self.post(payload(f"N{i}"), key=f"k{i}").json()["id"] for i in range(3)]
        Invoice.objects.filter(uuid=ids[0]).update(status=S.REPORTED, last_http_status=200)
        detail = self.get(f"/v1/invoices/{ids[0]}").json()
        self.assertEqual((detail["status"], detail["last_http_status"]), ("reported", 200))
        listing = self.get("/v1/invoices").json()
        self.assertEqual([i["counter"] for i in listing["results"]], [3, 2, 1])  # newest first
        self.assertEqual(listing["count"], 3)
        self.assertEqual(self.get("/v1/invoices?status=reported").json()["count"], 1)
        self.assertEqual(self.get("/v1/invoices?status=pending&limit=1").json()["results"][0]["counter"], 3)
        self.assertEqual(self.get("/v1/invoices?status=nonsense").status_code, 400)

    def test_errors_from_zatca_are_shown(self):
        created = self.post().json()
        Invoice.objects.update(status=S.REJECTED, last_response={"errors": [{"code": "BR-1", "message": "bad"}], "warnings": [], "raw": {"big": "x"}})
        body = self.get(f"/v1/invoices/{created['id']}").json()
        self.assertEqual(body["errors"], [{"code": "BR-1", "message": "bad"}])
        self.assertNotIn("raw", str(body))

    def test_another_units_invoices_do_not_exist_for_me(self):
        mine = self.post().json()["id"]
        other = make_unit("B")
        _, other_raw = ApiKey.create_for(other, "other")
        theirs = self.client.post("/v1/invoices", payload("INV-1"), format="json", HTTP_IDEMPOTENCY_KEY="k1", HTTP_AUTHORIZATION=f"Bearer {other_raw}")
        self.assertEqual(theirs.status_code, 201)  # same number and key are fine in another unit
        self.assertEqual(theirs.json()["counter"], 1)  # and it has its own chain
        theirs_id = theirs.json()["id"]
        for path in ("", "/xml", "/retry"):
            method = self.client.post if path == "/retry" else self.client.get
            self.assertEqual(method(f"/v1/invoices/{theirs_id}{path}", **self.auth).status_code, 404, path)
        self.assertEqual(self.get(f"/v1/invoices/{uuid_lib.uuid4()}").status_code, 404)
        self.assertEqual(self.get(f"/v1/invoices/{mine}").status_code, 200)
        self.assertEqual(self.get("/v1/invoices").json()["count"], 1)

    def test_xml_download_prefers_the_cleared_copy(self):
        created = self.post().json()
        invoice = Invoice.objects.get()
        response = self.get(f"/v1/invoices/{created['id']}/xml")
        self.assertEqual(response["Content-Type"], "application/xml; charset=utf-8")
        self.assertEqual(response.content.decode(), invoice.xml)
        Invoice.objects.update(cleared_xml="<Invoice>cleared</Invoice>")
        self.assertEqual(self.get(f"/v1/invoices/{created['id']}/xml").content.decode(), "<Invoice>cleared</Invoice>")

    # ---- retry

    def test_retry_rules(self):
        created = self.post().json()
        path = f"/v1/invoices/{created['id']}/retry"
        for stuck in (S.BLOCKED, S.REVIEW):
            Invoice.objects.update(status=stuck)
            with mock.patch("reporting.services.enqueue_report") as enqueue, self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(path, **self.auth)
            self.assertEqual((response.status_code, response.json()["status"]), (202, "pending"))
            enqueue.assert_called_once()
        before = Invoice.objects.values("xml", "invoice_hash", "icv", "pih").get()
        self.assertEqual(before["icv"], 1)
        for final in (S.REJECTED, S.REPORTED, S.PENDING, S.RETRYING):
            Invoice.objects.update(status=final)
            response = self.client.post(path, **self.auth)
            self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "not_retryable"), final)
        self.assertEqual(Invoice.objects.values("xml", "invoice_hash", "icv", "pih").get(), before)

    # ---- service endpoints

    def test_health_ready_and_docs_need_no_key(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.assertEqual(self.client.get("/readyz").json(), {"status": "ready"})
        self.assertEqual(self.client.get("/v1/schema").status_code, 200)
        self.assertEqual(self.client.get("/v1/docs").status_code, 200)

    def test_openapi_schema_is_valid_and_complete(self):
        out = StringIO()
        call_command("spectacular", "--validate", "--fail-on-warn", stdout=out)
        schema = out.getvalue()
        for path in ("/v1/invoices:", "/v1/invoices/{uuid}:", "/v1/invoices/{uuid}/xml:", "/v1/invoices/{uuid}/retry:", "Idempotency-Key", "bearerAuth"):
            self.assertIn(path, schema)
