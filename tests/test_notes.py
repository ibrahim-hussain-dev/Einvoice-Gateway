"""Standard (B2B) invoices and credit/debit notes.

ZATCA's sandbox accepts a credit note for an invoice that does not exist and one for twice the invoiced
amount (docs/spike-findings.md, week 9). So these rules belong to the gateway, and they are tested here:
the original must be this unit's own accepted invoice, and credit notes may not take off more than was invoiced.
"""

from decimal import Decimal
from unittest import skipUnless

from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient
from zatca_tools import INITIAL_PIH

from invoices.errors import InvalidInvoice
from invoices.models import Invoice
from invoices.services import issue_invoice
from reporting.services import report_invoice
from tests.fake_zatca_server import FakeZatcaServer
from tests.helpers import make_unit, with_key
from tests.test_concurrency import run_in_threads
from units.models import ApiKey
from zatca.base import Outcome
from zatca.fake import FakeAdapter
from zatca.library import LibraryAdapter

S = Invoice.Status
BUYER = {
    "name": "Buyer Trading Co.",
    "vat_number": "399999999800003",
    "address": {"street": "King Fahd Road", "building_number": "8228", "district": "Al Olaya", "city": "Riyadh", "postal_code": "12244"},
}


def invoice_body(number, quantity=2, **extra):
    """2 x 100 SAR plus 15% VAT is 230.00."""
    return {"type": "standard", "number": number, "buyer": BUYER, "items": [{"name": "Consulting", "quantity": quantity, "unit_price": 100}], **extra}


def note_body(number, original, kind="credit", quantity=1, **extra):
    """One unit is 115.00 with VAT."""
    return invoice_body(number, quantity, kind=kind, original_invoice=original, reason="Returned goods", **extra)


@with_key
@override_settings(ZATCA_ADAPTER="zatca.fake.FakeAdapter")
class NoteRuleTests(TestCase):
    def setUp(self):
        self.unit = make_unit("A")
        self.adapter = FakeAdapter()
        self.client = APIClient()
        _, raw = ApiKey.create_for(self.unit, "test")
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {raw}"}

    def issue(self, body, unit=None, adapter=None, accepted=True):
        adapter = adapter or self.adapter
        invoice, _ = issue_invoice(unit or self.unit, body["number"], body, adapter=adapter, dispatch=False)
        if accepted:
            invoice = report_invoice(invoice.pk, adapter)
            assert invoice.status == S.REPORTED, invoice.status
        return invoice

    def post(self, body):
        return self.client.post("/v1/invoices", body, format="json", HTTP_IDEMPOTENCY_KEY=f"key-{body['number']}", **self.auth)

    def chain_position(self):
        self.unit.chain.refresh_from_db()
        return self.unit.chain.icv

    # ---- what the gateway stores and shows

    def test_a_credit_note_keeps_its_original_reason_and_total(self):
        original = self.issue(invoice_body("INV-1"))
        self.assertEqual(original.total, Decimal("230.00"))
        response = self.post(note_body("CN-1", "INV-1"))
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual((response.data["kind"], response.data["original_invoice"], response.data["reason"], response.data["total"]), ("credit", "INV-1", "Returned goods", "115.00"))
        note = Invoice.objects.get(unit=self.unit, number="CN-1")
        self.assertEqual((note.original_id, note.total), (original.pk, Decimal("115.00")))

    def test_an_invoice_shows_no_original(self):
        response = self.post(invoice_body("INV-1"))
        self.assertEqual((response.status_code, response.data["original_invoice"], response.data["reason"]), (201, None, ""))
        self.assertEqual(self.client.get("/v1/invoices", **self.auth).data["results"][0]["original_invoice"], None)

    def test_a_note_without_original_or_reason_is_refused_and_uses_no_counter(self):
        self.issue(invoice_body("INV-1"))
        before = self.chain_position()
        for missing in ("original_invoice", "reason"):
            body = note_body("CN-1", "INV-1")
            del body[missing]
            response = self.post(body)
            self.assertEqual((response.status_code, response.data["error"]["code"]), (400, "invalid_invoice"), missing)
        self.assertEqual(self.chain_position(), before)

    def test_a_standard_invoice_needs_a_buyer(self):
        body = invoice_body("INV-1")
        del body["buyer"]
        response = self.post(body)
        self.assertEqual((response.status_code, response.data["error"]["code"]), (400, "invalid_invoice"))
        self.assertEqual(self.chain_position(), 0)

    # ---- which invoice a note may adjust

    def refused(self, body, status, code):
        before = self.chain_position()
        count = Invoice.objects.count()
        response = self.post(body)
        self.assertEqual((response.status_code, response.data["error"]["code"]), (status, code), response.content)
        self.assertEqual(self.chain_position(), before, "a refused note used a counter")
        self.assertEqual(Invoice.objects.count(), count, "a refused note was stored")

    def test_an_invoice_that_does_not_exist_cannot_be_adjusted(self):
        self.refused(note_body("CN-1", "NO-SUCH"), 400, "invalid_original_invoice")

    def test_another_units_invoice_cannot_be_adjusted(self):
        other = make_unit("B")
        self.issue(invoice_body("THEIRS"), unit=other)
        self.refused(note_body("CN-1", "THEIRS"), 400, "invalid_original_invoice")

    def test_a_note_cannot_adjust_another_note(self):
        self.issue(invoice_body("INV-1"))
        self.issue(note_body("CN-1", "INV-1"))
        self.refused(note_body("CN-2", "CN-1"), 400, "invalid_original_invoice")
        self.refused(note_body("DN-1", "CN-1", kind="debit"), 400, "invalid_original_invoice")

    def test_only_an_invoice_zatca_accepted_can_be_adjusted(self):
        self.issue(invoice_body("WAITING"), accepted=False)
        self.refused(note_body("CN-1", "WAITING"), 409, "original_not_reported")
        self.issue(invoice_body("REFUSED"), adapter=FakeAdapter([Outcome.REJECTED]), accepted=False)
        report_invoice(Invoice.objects.get(number="REFUSED").pk, FakeAdapter([Outcome.REJECTED]))
        self.assertEqual(Invoice.objects.get(number="REFUSED").status, S.REJECTED)
        self.refused(note_body("CN-2", "REFUSED"), 409, "original_not_reported")

    def test_once_the_original_is_accepted_the_note_goes_through(self):
        waiting = self.issue(invoice_body("INV-1"), accepted=False)
        self.refused(note_body("CN-1", "INV-1"), 409, "original_not_reported")
        report_invoice(waiting.pk, self.adapter)
        self.assertEqual(self.post(note_body("CN-1", "INV-1")).status_code, 201)

    # ---- how much credit is allowed

    def test_credit_notes_together_may_equal_the_invoice_but_not_exceed_it(self):
        self.issue(invoice_body("INV-1"))  # 230.00
        self.assertEqual(self.post(note_body("CN-1", "INV-1")).status_code, 201)  # 115.00
        self.assertEqual(self.post(note_body("CN-2", "INV-1")).status_code, 201)  # 115.00, together exactly 230.00
        self.refused(note_body("CN-3", "INV-1", quantity=1), 409, "credit_exceeds_original")

    def test_one_credit_note_for_more_than_the_invoice_is_refused(self):
        self.issue(invoice_body("INV-1"))  # the spike's line 7: 400 against 200, which ZATCA's sandbox accepted
        self.refused(note_body("CN-1", "INV-1", quantity=3), 409, "credit_exceeds_original")

    def test_the_message_says_how_much_was_invoiced_and_credited(self):
        self.issue(invoice_body("INV-1"))
        self.issue(note_body("CN-1", "INV-1"))
        message = self.post(note_body("CN-2", "INV-1", quantity=2)).data["error"]["message"]
        self.assertIn("230.00", message)
        self.assertIn("already credited 115.00", message)
        self.assertIn("this note 230.00", message)

    def test_a_credit_note_zatca_refused_does_not_use_up_the_allowance(self):
        self.issue(invoice_body("INV-1"))
        refused = FakeAdapter([Outcome.REJECTED])
        self.issue(note_body("CN-1", "INV-1", quantity=2), adapter=refused, accepted=False)
        report_invoice(Invoice.objects.get(number="CN-1").pk, refused)
        self.assertEqual(Invoice.objects.get(number="CN-1").status, S.REJECTED)
        self.assertEqual(self.post(note_body("CN-2", "INV-1", quantity=2)).status_code, 201)

    def test_a_credit_note_still_waiting_for_zatca_does_use_it_up(self):
        self.issue(invoice_body("INV-1"))
        self.issue(note_body("CN-1", "INV-1", quantity=2), accepted=False)  # it may still be accepted
        self.refused(note_body("CN-2", "INV-1"), 409, "credit_exceeds_original")

    def test_a_debit_note_raises_the_allowance_and_has_no_limit_of_its_own(self):
        self.issue(invoice_body("INV-1"))  # 230.00
        self.issue(note_body("DN-1", "INV-1", kind="debit", quantity=4))  # +460.00, more than the invoice itself
        self.assertEqual(self.post(note_body("CN-1", "INV-1", quantity=6)).status_code, 201)  # 690.00 = 230 + 460
        self.refused(note_body("CN-2", "INV-1"), 409, "credit_exceeds_original")

    def test_a_row_without_a_recorded_total_cannot_be_credited_blindly(self):
        original = self.issue(invoice_body("INV-1"))
        Invoice.objects.filter(pk=original.pk).update(total=None)
        self.refused(note_body("CN-1", "INV-1"), 400, "invalid_original_invoice")

    def test_a_simplified_credit_note_follows_the_same_rules(self):
        simple = {"type": "simplified", "number": "S-1", "items": [{"name": "Coffee", "quantity": 2, "unit_price": 10}]}
        self.issue(simple)
        note = {"type": "simplified", "kind": "credit", "number": "SCN-1", "original_invoice": "S-1", "reason": "Returned", "items": [{"name": "Coffee", "quantity": 3, "unit_price": 10}]}
        self.refused(note, 409, "credit_exceeds_original")
        note["items"][0]["quantity"] = 2
        self.assertEqual(self.post(note).status_code, 201)

    def test_the_same_request_again_is_a_replay_not_a_second_credit(self):
        self.issue(invoice_body("INV-1"))
        first = self.post(note_body("CN-1", "INV-1", quantity=2))
        again = self.post(note_body("CN-1", "INV-1", quantity=2))
        self.assertEqual((first.status_code, again.status_code, again["Idempotent-Replayed"]), (201, 200, "true"))
        self.assertEqual(Invoice.objects.filter(kind="credit").count(), 1)

    def test_the_fake_adds_vat_the_way_the_real_library_does(self):
        """The rules above rely on the fake's total. Keep it honest against the real SDK."""
        server = FakeZatcaServer()
        real = LibraryAdapter(http_client=server.client())
        credentials = real.onboard()
        for items in ([{"name": "A", "quantity": 2, "unit_price": 100}], [{"name": "B", "quantity": 3, "unit_price": 19.99}, {"name": "C", "quantity": 1, "unit_price": 0.35}]):
            body = {"type": "simplified", "number": "X", "items": items}
            self.assertEqual(real.sign(credentials, body, 1, INITIAL_PIH).total, FakeAdapter().sign({}, body, 1, INITIAL_PIH).total, items)


@with_key
@skipUnless(connection.vendor == "postgresql", "row locking only exists on PostgreSQL")
class NoteConcurrencyTests(TransactionTestCase):
    def test_parallel_credit_notes_cannot_together_exceed_the_invoice(self):
        unit = make_unit()
        adapter = FakeAdapter()
        original, _ = issue_invoice(unit, "k-INV", invoice_body("INV-1"), adapter=adapter, dispatch=False)  # 230.00
        report_invoice(original.pk, adapter)
        outcomes = []

        def work(i):
            try:
                issue_invoice(unit, f"k-{i}", note_body(f"CN-{i}", "INV-1"), adapter=adapter, dispatch=False)  # 115.00 each
                outcomes.append("issued")
            except Exception as error:  # noqa: BLE001
                outcomes.append(type(error).__name__)

        self.assertEqual(run_in_threads(8, work), [])
        self.assertEqual(sorted(outcomes), ["CreditExceedsOriginal"] * 6 + ["issued"] * 2)
        credited = sum(Invoice.objects.filter(unit=unit, kind="credit").values_list("total", flat=True))
        self.assertEqual(credited, Decimal("230.00"))
        counters = list(Invoice.objects.filter(unit=unit).order_by("icv").values_list("icv", flat=True))
        self.assertEqual(counters, [1, 2, 3])  # the six refused notes left no gap in the chain


@with_key
class RealLibraryNoteTests(TestCase):
    """The real SDK signs real XML. ZATCA's server is replaced by FakeZatcaServer."""

    def setUp(self):
        self.server = FakeZatcaServer()
        self.adapter = LibraryAdapter(http_client=self.server.client())
        from units.services import create_unit

        self.unit = create_unit("Lib", "399999999900003", self.adapter.onboard())

    def issue(self, body, accepted=True):
        invoice, _ = issue_invoice(self.unit, body["number"], body, adapter=self.adapter, dispatch=False)
        return report_invoice(invoice.pk, self.adapter) if accepted else invoice

    def test_a_standard_invoice_is_cleared_and_the_stamped_copy_is_kept(self):
        invoice = self.issue(invoice_body("INV-1"))
        self.assertEqual(invoice.status, S.REPORTED)
        self.assertTrue(self.server.paths[0].endswith("/invoices/clearance/single"))
        self.assertIn("cleared by ZATCA", invoice.cleared_xml)
        self.assertNotIn("cleared by ZATCA", invoice.xml)  # our own signed copy is kept as it was
        self.assertEqual(invoice.total, Decimal("230.00"))

    def test_a_simplified_invoice_is_reported_not_cleared(self):
        invoice = self.issue({"type": "simplified", "number": "S-1", "items": [{"name": "Coffee", "quantity": 1, "unit_price": 10}]})
        self.assertTrue(self.server.paths[0].endswith("/invoices/reporting/single"))
        self.assertEqual((invoice.status, invoice.cleared_xml), (S.REPORTED, ""))

    def test_the_xml_download_serves_the_cleared_copy_for_b2b(self):
        invoice = self.issue(invoice_body("INV-1"))
        _, raw = ApiKey.create_for(self.unit, "test")
        response = APIClient().get(f"/v1/invoices/{invoice.uuid}/xml", HTTP_AUTHORIZATION=f"Bearer {raw}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"cleared by ZATCA", response.content)

    def test_credit_and_debit_notes_carry_the_reference_and_reason_in_their_xml(self):
        self.issue(invoice_body("INV-1"))
        credit = self.issue(note_body("CN-1", "INV-1"))
        debit = self.issue(note_body("DN-1", "INV-1", kind="debit"))
        for note, code in ((credit, "381"), (debit, "383")):
            self.assertRegex(note.xml, rf'<cbc:InvoiceTypeCode name="0100000">{code}</cbc:InvoiceTypeCode>')
            self.assertRegex(note.xml, r"<cac:BillingReference>\s*<cac:InvoiceDocumentReference>\s*<cbc:ID>INV-1</cbc:ID>")
            self.assertIn("<cbc:InstructionNote>Returned goods</cbc:InstructionNote>", note.xml)
            self.assertEqual(note.status, S.REPORTED)
        self.assertEqual((credit.original.number, debit.original.number), ("INV-1", "INV-1"))

    def test_notes_sit_in_the_same_chain_as_invoices(self):
        a = self.issue(invoice_body("INV-1"))
        b = self.issue(note_body("CN-1", "INV-1"))
        c = self.issue({"type": "simplified", "number": "S-1", "items": [{"name": "Coffee", "quantity": 1, "unit_price": 10}]})
        self.assertEqual([x.icv for x in (a, b, c)], [1, 2, 3])
        self.assertEqual((b.pih, c.pih), (a.invoice_hash, b.invoice_hash))

    def test_the_librarys_own_rules_are_passed_on_with_their_codes(self):
        cases = {
            "a standard invoice without a buyer": ({k: v for k, v in invoice_body("X1").items() if k != "buyer"}, None),
            "a buyer without an address": (invoice_body("X2", buyer={"name": "Buyer", "vat_number": "399999999800003"}), "BR-KSA-10"),
            "a credit note without original_invoice": ({k: v for k, v in note_body("X3", "INV-1").items() if k != "original_invoice"}, "BR-KSA-56"),
            "a credit note without a reason": ({k: v for k, v in note_body("X4", "INV-1").items() if k != "reason"}, "BR-KSA-17"),
        }
        self.issue(invoice_body("INV-1"))
        before = self.unit.chain.__class__.objects.get(unit=self.unit).icv
        for name, (body, rule) in cases.items():
            with self.subTest(name):
                with self.assertRaises(InvalidInvoice) as raised:
                    issue_invoice(self.unit, body["number"], body, adapter=self.adapter, dispatch=False)
                if rule:
                    self.assertIn(rule, [d.get("rule") for d in raised.exception.details])
        self.assertEqual(self.unit.chain.__class__.objects.get(unit=self.unit).icv, before)

    def test_zatca_refusing_a_clearance_is_stored_like_any_rejection(self):
        from tests.fake_zatca_server import REJECT

        self.server.replies = [(400, {**REJECT, "clearanceStatus": "NOT_CLEARED"})]
        invoice = self.issue(invoice_body("INV-1"))
        self.assertEqual((invoice.status, invoice.last_http_status), (S.REJECTED, 400))
        self.assertEqual(invoice.cleared_xml, "")


@with_key
class TotalBackfillTests(TestCase):
    """Rows from before the gateway recorded totals get them from their signed XML (migration 0002)."""

    def test_the_total_is_read_back_from_the_signed_xml(self):
        import importlib

        from django.apps import apps

        migration = importlib.import_module("invoices.migrations.0002_invoice_notes_and_total")
        server = FakeZatcaServer()
        adapter = LibraryAdapter(http_client=server.client())
        from units.services import create_unit

        unit = create_unit("Old", "399999999900003", adapter.onboard())
        good, _ = issue_invoice(unit, "k1", invoice_body("INV-1", quantity=3), adapter=adapter, dispatch=False)
        broken, _ = issue_invoice(unit, "k2", invoice_body("INV-2"), adapter=adapter, dispatch=False)
        Invoice.objects.filter(pk=good.pk).update(total=None)
        Invoice.objects.filter(pk=broken.pk).update(total=None, xml="<not an invoice/>")

        migration.fill_totals(apps, None)

        self.assertEqual(Invoice.objects.get(pk=good.pk).total, Decimal("345.00"))
        self.assertIsNone(Invoice.objects.get(pk=broken.pk).total)  # nothing to read, so it stays unknown rather than guessed
