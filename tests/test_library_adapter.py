"""The real zatca-tools-sdk, signing real XML, with ZATCA's server replaced by FakeZatcaServer."""

import base64

import httpx
from django.test import TestCase

from invoices.errors import InvalidInvoice
from invoices.models import Invoice
from invoices.services import issue_invoice
from reporting.services import report_invoice
from tests.fake_zatca_server import REJECT, FakeZatcaServer
from tests.helpers import payload, with_key
from units.services import create_unit
from zatca.base import Outcome
from zatca.library import LibraryAdapter

S = Invoice.Status


@with_key
class LibraryAdapterTests(TestCase):
    def build(self, replies=None):
        self.server = FakeZatcaServer(replies)
        self.adapter = LibraryAdapter(http_client=self.server.client())
        self.unit = create_unit("Lib unit", "399999999900003", self.adapter.onboard())

    def issue(self, number):
        return issue_invoice(self.unit, number, payload(number), adapter=self.adapter, dispatch=False)[0]

    def test_chain_state_from_our_database_ends_up_in_the_signed_xml(self):
        self.build()
        a, b = self.issue("A"), self.issue("B")
        self.assertIn("<cbc:UUID>1</cbc:UUID>", a.xml)
        self.assertIn("<cbc:UUID>2</cbc:UUID>", b.xml)
        self.assertIn(f">{a.invoice_hash}</cbc:EmbeddedDocumentBinaryObject>", b.xml)  # B's previous-hash field holds A's hash
        self.assertEqual(b.pih, a.invoice_hash)

    def test_reported_end_to_end(self):
        self.build()
        inv = report_invoice(self.issue("A").pk, self.adapter)
        self.assertEqual((inv.status, inv.last_http_status), (S.REPORTED, 200))
        sent = self.server.reports[0]
        self.assertEqual(sent["invoiceHash"], inv.invoice_hash)
        self.assertEqual(sent["uuid"], str(inv.uuid))
        self.assertEqual(base64.b64decode(sent["invoice"]).decode(), inv.xml)

    def test_resending_sends_byte_for_byte_the_same_request(self):
        self.build([(500, {}), (200, {"validationResults": {"status": "PASS"}, "reportingStatus": "REPORTED"})])
        inv = self.issue("A")
        self.assertEqual(report_invoice(inv.pk, self.adapter).status, S.RETRYING)
        self.assertEqual(report_invoice(inv.pk, self.adapter).status, S.REPORTED)
        self.assertEqual(self.server.reports[0], self.server.reports[1])

    def test_rejection_is_stored_with_zatcas_reasons(self):
        self.build([(400, REJECT)])
        inv = report_invoice(self.issue("A").pk, self.adapter)
        self.assertEqual((inv.status, inv.last_http_status), (S.REJECTED, 400))
        self.assertEqual(inv.last_response["errors"][0]["code"], "BR-KSA-X")

    def test_how_each_answer_is_classified(self):
        cases = {
            "401": ((401, {"message": "no"}), S.BLOCKED),
            "403": ((403, {"message": "no"}), S.BLOCKED),
            "429": ((429, {}), S.RETRYING),
            "500": ((500, {}), S.RETRYING),
            "503": ((503, {}), S.RETRYING),
            "409": ((409, {"message": "duplicate"}), S.REVIEW),
            "no connection": (httpx.ConnectError("down"), S.RETRYING),
            "timeout": (httpx.ReadTimeout("slow"), S.RETRYING),
        }
        for name, (reply, expected) in cases.items():
            with self.subTest(name):
                self.build([reply])
                inv = report_invoice(self.issue("A").pk, self.adapter)
                self.assertEqual(inv.status, expected)

    def test_invalid_invoice_is_explained_and_uses_no_counter(self):
        self.build()
        bad = {"type": "simplified", "number": "X", "items": [{"name": "Thing", "quantity": 1, "unit_price": -5}]}
        with self.assertRaises(InvalidInvoice) as raised:
            issue_invoice(self.unit, "X", bad, adapter=self.adapter, dispatch=False)
        self.assertTrue(raised.exception.details)
        self.unit.chain.refresh_from_db()
        self.assertEqual(self.unit.chain.icv, 0)

    def test_sandbox_only(self):
        with self.assertRaises(ValueError):
            LibraryAdapter(environment="production")

    def test_outcome_enum_values_are_stable(self):
        self.assertEqual({o.value for o in Outcome}, {"reported", "rejected", "retry", "blocked", "review"})
