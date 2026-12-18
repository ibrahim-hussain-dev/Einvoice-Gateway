from unittest import mock

from django.db import IntegrityError, transaction
from django.test import TestCase

from invoices.errors import ChainIntegrityError, DuplicateInvoiceNumber, IdempotencyConflict, InvalidInvoice
from invoices.models import Invoice
from invoices.services import issue_invoice
from tests.helpers import make_unit, payload, with_key
from zatca.fake import FakeAdapter


@with_key
class ChainTests(TestCase):
    def setUp(self):
        self.unit = make_unit()
        self.adapter = FakeAdapter()

    def issue(self, number, key=None, **kw):
        return issue_invoice(self.unit, key or number, payload(number), adapter=self.adapter, dispatch=False, **kw)

    def test_each_invoice_chains_from_the_one_before(self):
        a, _ = self.issue("A")
        b, _ = self.issue("B")
        c, _ = self.issue("C")
        self.assertEqual([a.icv, b.icv, c.icv], [1, 2, 3])
        self.assertEqual(b.pih, a.invoice_hash)
        self.assertEqual(c.pih, b.invoice_hash)
        self.unit.chain.refresh_from_db()
        self.assertEqual((self.unit.chain.icv, self.unit.chain.last_hash), (3, c.invoice_hash))

    def test_first_invoice_uses_the_fixed_initial_hash(self):
        from zatca_tools import INITIAL_PIH

        a, _ = self.issue("A")
        self.assertEqual((a.icv, a.pih), (1, INITIAL_PIH))

    def test_same_key_and_body_returns_the_same_invoice(self):
        a, created = self.issue("A", key="k1")
        again, created_again = self.issue("A", key="k1")
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(a.pk, again.pk)
        self.assertEqual(Invoice.objects.count(), 1)
        self.unit.chain.refresh_from_db()
        self.assertEqual(self.unit.chain.icv, 1)

    def test_same_key_with_a_different_body_is_refused(self):
        self.issue("A", key="k1")
        with self.assertRaises(IdempotencyConflict):
            issue_invoice(self.unit, "k1", payload("A", discount=5), adapter=self.adapter, dispatch=False)
        self.unit.chain.refresh_from_db()
        self.assertEqual(self.unit.chain.icv, 1)

    def test_duplicate_number_under_another_key_is_refused(self):
        self.issue("A", key="k1")
        with self.assertRaises(DuplicateInvoiceNumber):
            self.issue("A", key="k2")
        self.unit.chain.refresh_from_db()
        self.assertEqual(self.unit.chain.icv, 1)

    def test_invalid_invoice_does_not_use_a_counter(self):
        with self.assertRaises(InvalidInvoice):
            issue_invoice(self.unit, "k", {"type": "simplified", "number": "X", "items": []}, adapter=self.adapter, dispatch=False)
        self.assertEqual(Invoice.objects.count(), 0)
        self.unit.chain.refresh_from_db()
        self.assertEqual(self.unit.chain.icv, 0)
        a, _ = self.issue("A")
        self.assertEqual(a.icv, 1)

    def test_caller_cannot_set_the_chain_fields(self):
        for field in ("icv", "pih", "uuid"):
            with self.assertRaises(InvalidInvoice, msg=field):
                issue_invoice(self.unit, "k", payload("A", **{field: 5}), adapter=self.adapter, dispatch=False)

    def test_key_and_number_are_required(self):
        with self.assertRaises(InvalidInvoice):
            issue_invoice(self.unit, "", payload("A"), adapter=self.adapter, dispatch=False)
        with self.assertRaises(InvalidInvoice):
            issue_invoice(self.unit, "k", {"type": "simplified", "items": [{}]}, adapter=self.adapter, dispatch=False)

    def test_failure_after_signing_rolls_the_counter_back(self):
        with mock.patch("invoices.services.Invoice.objects.create", side_effect=RuntimeError("disk full")):
            with self.assertRaises(RuntimeError):
                self.issue("A")
        self.unit.chain.refresh_from_db()
        self.assertEqual(self.unit.chain.icv, 0)
        a, _ = self.issue("A")
        self.assertEqual(a.icv, 1)

    def test_signer_that_ignores_the_chain_is_caught(self):
        real_sign = self.adapter.sign
        self.adapter.sign = lambda creds, p, icv, pih: real_sign(creds, p, icv + 1, pih)
        with self.assertRaises(ChainIntegrityError):
            self.issue("A")
        self.assertEqual(Invoice.objects.count(), 0)

    def test_database_refuses_a_repeated_counter(self):
        a, _ = self.issue("A")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Invoice.objects.filter(pk=a.pk).update(icv=1)
            clone = Invoice.objects.get(pk=a.pk)
            clone.pk, clone.uuid, clone.number, clone.idempotency_key = None, "6f9619ff-8b86-d011-b42d-00c04fc964ff", "B", "kb"
            clone.save()

    def test_units_have_separate_chains(self):
        other = make_unit("Other")
        a, _ = self.issue("A")
        b, _ = issue_invoice(other, "A", payload("A"), adapter=self.adapter, dispatch=False)
        self.assertEqual((a.icv, b.icv), (1, 1))
