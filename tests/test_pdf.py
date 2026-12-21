"""GET /v1/invoices/{id}/pdf: who may print what, and what the real library puts in the file."""

import logging
import re
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from invoices.models import Invoice
from invoices.services import issue_invoice
from reporting.services import report_invoice
from tests.fake_zatca_server import FakeZatcaServer
from tests.helpers import make_unit, with_key
from tests.test_notes import BUYER, invoice_body, note_body
from units.models import ApiKey
from units.services import create_unit
from zatca.base import Outcome, PdfError, SubmitOutcome
from zatca.fake import FakeAdapter
from zatca.library import LibraryAdapter

S = Invoice.Status
CLEARED = "<Invoice><ID>cleared copy</ID></Invoice>"
SIMPLE = {"type": "simplified", "number": "S-1", "items": [{"name": "Coffee", "quantity": 2, "unit_price": 10}]}


class PdfTestBase(TestCase):
    def setUp(self):
        cache.clear()
        self.unit = make_unit("A")
        self.client = APIClient()
        _, raw = ApiKey.create_for(self.unit, "test")
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {raw}"}

    def pdf(self, invoice, **extra):
        return self.client.get(f"/v1/invoices/{invoice.uuid}/pdf", **self.auth, **extra)


@with_key
class PdfRuleTests(PdfTestBase):
    """With the fake adapter, so the rules are tested apart from the drawing."""

    def setUp(self):
        super().setUp()
        self.adapter = FakeAdapter()
        patcher = mock.patch("invoices.printing.get_adapter", return_value=self.adapter)
        patcher.start()
        self.addCleanup(patcher.stop)

    def issue(self, body, outcome=None, sent=True):
        adapter = FakeAdapter([outcome] if outcome else [])
        invoice, _ = issue_invoice(self.unit, body["number"], body, adapter=adapter, dispatch=False)
        return report_invoice(invoice.pk, adapter) if sent else invoice

    def cleared(self):
        return SubmitOutcome(Outcome.REPORTED, http_status=200, cleared_xml=CLEARED)

    def refused(self, invoice, fragment):
        response = self.pdf(invoice)
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "not_printable"), response.content)
        self.assertIn(fragment, response.json()["error"]["message"])
        self.assertEqual(self.adapter.printed, [], "a refused invoice was drawn anyway")

    # ---- standard (B2B)

    def test_a_cleared_standard_invoice_is_printed_from_zatcas_copy(self):
        invoice = self.issue(invoice_body("INV-1"), self.cleared())
        response = self.pdf(invoice)
        self.assertEqual((response.status_code, response["Content-Type"]), (200, "application/pdf"))
        self.assertEqual(self.adapter.printed, [(CLEARED, True)])
        self.assertTrue(response.content.startswith(b"%PDF"))
        self.assertEqual(response["Content-Disposition"], 'inline; filename="INV-1.pdf"')
        self.assertEqual(response["Cache-Control"], "private, no-store")

    def test_a_credit_note_is_printed_like_an_invoice(self):
        self.issue(invoice_body("INV-1"))
        note = self.issue(note_body("CN-1", "INV-1"), self.cleared())
        self.assertEqual(self.pdf(note).status_code, 200)

    def test_a_standard_invoice_is_not_printed_before_zatca_clears_it(self):
        for outcome, sent in ((None, False), (Outcome.RETRY, True), (Outcome.BLOCKED, True), (Outcome.REVIEW, True)):
            with self.subTest(outcome=outcome):
                body = invoice_body(f"INV-{outcome}-{sent}")
                invoice = self.issue(body, outcome, sent)
                self.refused(invoice, "only once ZATCA has cleared it")

    def test_a_rejected_standard_invoice_is_never_printed(self):
        self.refused(self.issue(invoice_body("INV-1"), Outcome.REJECTED), "rejected")

    def test_a_cleared_invoice_whose_stamped_copy_was_not_kept_is_not_printed_from_our_own_copy(self):
        invoice = self.issue(invoice_body("INV-1"))  # the fake answers REPORTED with no stamped copy
        self.assertEqual((invoice.status, invoice.cleared_xml), (S.REPORTED, ""))
        self.refused(invoice, "stamped copy was not stored")

    # ---- simplified (B2C)

    def test_a_simplified_receipt_can_be_printed_while_it_waits_for_zatca(self):
        invoice = self.issue(SIMPLE, sent=False)
        self.assertEqual(invoice.status, S.PENDING)
        self.assertEqual(self.pdf(invoice).status_code, 200)
        self.assertEqual(self.adapter.printed, [(invoice.xml, False)])

    def test_a_simplified_invoice_is_printed_in_every_state_but_rejected(self):
        for outcome in (None, Outcome.RETRY, Outcome.BLOCKED, Outcome.REVIEW):
            with self.subTest(outcome=outcome):
                invoice = self.issue({**SIMPLE, "number": f"S-{outcome}"}, outcome)
                self.assertEqual(self.pdf(invoice).status_code, 200)

    def test_a_rejected_simplified_invoice_is_never_printed(self):
        self.refused(self.issue(SIMPLE, Outcome.REJECTED), "rejected")

    # ---- access

    def test_another_units_invoice_is_not_found_and_no_key_is_refused(self):
        other = make_unit("B")
        theirs, _ = issue_invoice(other, "k", SIMPLE, adapter=FakeAdapter(), dispatch=False)
        self.assertEqual(self.pdf(theirs).status_code, 404)
        self.assertEqual(self.client.get(f"/v1/invoices/{theirs.uuid}/pdf").status_code, 401)
        self.assertEqual(self.adapter.printed, [])

    def test_the_file_name_is_the_invoice_number_made_safe(self):
        cases = {"INV/2026 001": "INV-2026-001.pdf", 'A"B\r\nX: y': "A-B-X-y.pdf", "فاتورة-١": None, "///": None}
        for number, expected in cases.items():
            with self.subTest(number=number):
                invoice = self.issue({**SIMPLE, "number": number})
                header = self.pdf(invoice)["Content-Disposition"]
                self.assertEqual(header, f'inline; filename="{expected or f"{invoice.uuid}.pdf"}"')
                self.assertNotIn("\n", header)

    # ---- when drawing fails

    def test_a_drawing_failure_is_a_500_that_leaks_nothing(self):
        invoice = self.issue(SIMPLE)
        self.adapter.render_pdf = mock.Mock(side_effect=PdfError("secret detail: /app/some/path"))
        with self.assertLogs("api.views", level=logging.ERROR):
            response = self.pdf(invoice)
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (500, "pdf_failed"))
        self.assertNotIn("secret", response.content.decode())


@with_key
@override_settings(ZATCA_ADAPTER="zatca.fake.FakeAdapter", RATE_LIMIT_READ_PER_MINUTE=50, RATE_LIMIT_WRITE_PER_MINUTE=50, RATE_LIMIT_PDF_PER_MINUTE=2)
class PdfRateLimitTests(PdfTestBase):
    def test_pdfs_have_a_budget_of_their_own(self):
        adapter = FakeAdapter()
        invoice, _ = issue_invoice(self.unit, "k", SIMPLE, adapter=adapter, dispatch=False)
        with mock.patch("invoices.printing.get_adapter", return_value=adapter):
            first, second, third = (self.pdf(invoice) for _ in range(3))
        self.assertEqual([first.status_code, second.status_code, third.status_code], [200, 200, 429])
        self.assertEqual((first["X-RateLimit-Limit"], first["X-RateLimit-Remaining"]), ("2", "1"))
        self.assertGreaterEqual(int(third["Retry-After"]), 1)
        # An ordinary read still has its whole budget, and the pdf requests did not use any of it.
        read = self.client.get(f"/v1/invoices/{invoice.uuid}", **self.auth)
        self.assertEqual((read.status_code, read["X-RateLimit-Limit"], read["X-RateLimit-Remaining"]), (200, "50", "49"))

    def test_zero_turns_the_pdf_limit_off(self):
        adapter = FakeAdapter()
        invoice, _ = issue_invoice(self.unit, "k", SIMPLE, adapter=adapter, dispatch=False)
        with override_settings(RATE_LIMIT_PDF_PER_MINUTE=0), mock.patch("invoices.printing.get_adapter", return_value=adapter):
            self.assertEqual([self.pdf(invoice).status_code for _ in range(5)], [200] * 5)


@with_key
class RealPdfTests(PdfTestBase):
    """The real library draws the real signed XML. ZATCA's server is replaced by FakeZatcaServer."""

    def setUp(self):
        super().setUp()
        self.server = FakeZatcaServer()
        self.adapter = LibraryAdapter(http_client=self.server.client())
        self.unit = create_unit("Lib", "399999999900003", self.adapter.onboard())
        _, raw = ApiKey.create_for(self.unit, "lib")
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {raw}"}
        patcher = mock.patch("invoices.printing.get_adapter", return_value=self.adapter)
        patcher.start()
        self.addCleanup(patcher.stop)

    def issue(self, body, sent=True):
        invoice, _ = issue_invoice(self.unit, body["number"], body, adapter=self.adapter, dispatch=False)
        return report_invoice(invoice.pk, self.adapter) if sent else invoice

    def test_a_cleared_standard_invoice_is_a_pdf_a3_carrying_zatcas_stamped_xml(self):
        invoice = self.issue(invoice_body("INV-1"))
        pdf = self.pdf(invoice).content
        self.assertTrue(pdf.startswith(b"%PDF-1.7"))
        self.assertRegex(pdf, rb"<pdfaid:part>3</pdfaid:part>")
        self.assertRegex(pdf, rb"<pdfaid:conformance>B</pdfaid:conformance>")
        self.assertIn(invoice.cleared_xml.encode(), pdf)  # the XML of record travels inside the file
        self.assertIn(b"cleared by ZATCA", pdf)
        self.assertRegex(pdf, rb"/AFRelationship\s*/Alternative")

    def test_a_simplified_receipt_carries_the_xml_the_gateway_signed(self):
        invoice = self.issue(SIMPLE)
        pdf = self.pdf(invoice).content
        self.assertIn(invoice.xml.encode(), pdf)
        self.assertRegex(pdf, rb"<pdfaid:part>3</pdfaid:part>")

    def test_credit_and_debit_notes_carry_their_reference_in_the_embedded_xml(self):
        self.issue(invoice_body("INV-1"))
        for number, kind in (("CN-1", "credit"), ("DN-1", "debit")):
            note = self.issue(note_body(number, "INV-1", kind=kind))
            pdf = self.pdf(note).content
            self.assertRegex(pdf, rb"<cbc:ID>INV-1</cbc:ID>")
            self.assertIn(b"Returned goods", pdf)

    def test_arabic_names_and_many_lines_do_not_break_the_drawing(self):
        arabic = {**BUYER, "name": "مؤسسة المشتري للتجارة"}
        invoice = self.issue(invoice_body("INV-1", buyer=arabic, items=[{"name": f"خدمات استشارية {i}", "quantity": 1, "unit_price": 10 + i} for i in range(60)]))
        response = self.pdf(invoice)
        self.assertEqual(response.status_code, 200)
        self.assertGreater(len(re.findall(rb"/Type\s*/Page\b", response.content)), 1)  # 60 lines run over to more pages

    def test_an_invoice_number_with_odd_characters_still_prints(self):
        invoice = self.issue({**SIMPLE, "number": "INV/2026/001"})
        self.assertEqual(self.pdf(invoice).status_code, 200)

    def test_the_libraries_own_mark_is_left_off_the_merchants_invoice(self):
        invoice = self.issue(SIMPLE)
        with mock.patch("zatca.library.render_library_pdf", wraps=__import__("zatca_tools.pdf", fromlist=["render"]).render) as render:
            self.assertEqual(self.pdf(invoice).status_code, 200)
        (_, design), kwargs = render.call_args
        self.assertFalse(design.zatca_tools_mark)
        self.assertEqual(kwargs, {"cleared": False})

    def test_garbage_xml_is_reported_as_a_drawing_failure_not_a_crash(self):
        invoice = self.issue(SIMPLE)
        Invoice.objects.filter(pk=invoice.pk).update(xml="<not an invoice/>")
        with self.assertLogs("api.views", level=logging.ERROR):
            response = self.pdf(invoice)
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (500, "pdf_failed"))
