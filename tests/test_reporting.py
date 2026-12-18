from unittest import mock

from django.test import TestCase

from invoices.models import Invoice
from invoices.services import issue_invoice
from reporting.services import report_invoice
from reporting.tasks import backoff_seconds, report_invoice_task
from tests.helpers import make_unit, payload, with_key
from zatca.base import Outcome, SubmitOutcome
from zatca.fake import FakeAdapter

S = Invoice.Status


@with_key
class ReportingTests(TestCase):
    def setUp(self):
        self.unit = make_unit()

    def issue(self, adapter, number):
        invoice, _ = issue_invoice(self.unit, number, payload(number), adapter=adapter, dispatch=False)
        return invoice

    def test_reported(self):
        adapter = FakeAdapter()
        inv = report_invoice(self.issue(adapter, "A").pk, adapter)
        self.assertEqual((inv.status, inv.attempts, inv.last_http_status), (S.REPORTED, 1, 200))
        self.assertIsNotNone(inv.reported_at)

    def test_rejected_invoice_keeps_its_place_and_the_next_one_chains_from_it(self):
        adapter = FakeAdapter(script=[SubmitOutcome(Outcome.REJECTED, 400, errors=({"code": "X", "message": "bad"},))], strict=True)
        a = report_invoice(self.issue(adapter, "A").pk, adapter)
        b = report_invoice(self.issue(adapter, "B").pk, adapter)
        self.assertEqual(a.status, S.REJECTED)
        self.assertEqual(a.last_response["errors"][0]["code"], "X")
        self.assertEqual((b.icv, b.pih), (2, a.invoice_hash))
        self.assertEqual(b.status, S.REPORTED)  # the strict fake accepts it only if the chain is intact
        self.unit.chain.refresh_from_db()
        self.assertEqual(self.unit.chain.icv, 2)

    def test_rejected_invoice_is_never_sent_again(self):
        adapter = FakeAdapter(script=[Outcome.REJECTED])
        inv = self.issue(adapter, "A")
        report_invoice(inv.pk, adapter)
        report_invoice(inv.pk, adapter)
        self.assertEqual(len(adapter.submissions), 1)

    def test_retry_sends_the_identical_invoice_again(self):
        adapter = FakeAdapter(script=[Outcome.RETRY, Outcome.RETRY], strict=True)
        inv = self.issue(adapter, "A")
        first = report_invoice(inv.pk, adapter)
        self.assertEqual((first.status, first.attempts), (S.RETRYING, 1))
        report_invoice(inv.pk, adapter)
        final = report_invoice(inv.pk, adapter)
        self.assertEqual((final.status, final.attempts), (S.REPORTED, 3))
        self.assertEqual(len({(s.uuid, s.hash, s.icv, s.pih, s.xml) for s in adapter.submissions}), 1)
        self.assertEqual(len(adapter.submissions), 3)

    def test_reported_invoice_is_not_sent_again(self):
        adapter = FakeAdapter()
        inv = self.issue(adapter, "A")
        report_invoice(inv.pk, adapter)
        report_invoice(inv.pk, adapter)
        self.assertEqual(len(adapter.submissions), 1)

    def test_blocked_and_review_stop_retrying(self):
        adapter = FakeAdapter(script=[Outcome.BLOCKED, Outcome.REVIEW])
        a = report_invoice(self.issue(adapter, "A").pk, adapter)
        b = report_invoice(self.issue(adapter, "B").pk, adapter)
        self.assertEqual((a.status, b.status), (S.BLOCKED, S.REVIEW))
        report_invoice(a.pk, adapter)
        report_invoice(b.pk, adapter)
        self.assertEqual(len(adapter.submissions), 2)

    def test_signed_content_never_changes_when_reporting(self):
        adapter = FakeAdapter(script=[Outcome.RETRY])
        inv = self.issue(adapter, "A")
        before = Invoice.objects.values("xml", "invoice_hash", "icv", "pih", "uuid").get(pk=inv.pk)
        report_invoice(inv.pk, adapter)
        report_invoice(inv.pk, adapter)
        self.assertEqual(Invoice.objects.values("xml", "invoice_hash", "icv", "pih", "uuid").get(pk=inv.pk), before)

    def test_task_retries_until_reported(self):
        adapter = FakeAdapter(script=[Outcome.RETRY, Outcome.RETRY])
        inv = self.issue(adapter, "A")
        with mock.patch("reporting.services.get_adapter", return_value=adapter):
            report_invoice_task.apply(args=[inv.pk])
        inv.refresh_from_db()
        self.assertEqual((inv.status, inv.attempts), (S.REPORTED, 3))

    def test_backoff_grows_and_stops_at_an_hour(self):
        self.assertEqual([backoff_seconds(n) for n in (1, 2, 3)], [30, 60, 120])
        self.assertEqual(backoff_seconds(50), 3600)


class StrictFakeTests(TestCase):
    """The strict fake must itself catch a broken chain, or the tests above prove nothing."""

    def sign(self, adapter, number, icv, pih):
        return adapter.sign({}, payload(number), icv, pih)

    def test_gap_wrong_hash_and_repeat_are_rejected(self):
        from zatca_tools import INITIAL_PIH

        adapter = FakeAdapter(strict=True)
        one = self.sign(adapter, "1", 1, INITIAL_PIH)
        self.assertEqual(adapter.submit({}, one).kind, Outcome.REPORTED)
        gap = self.sign(adapter, "3", 3, one.hash)
        wrong = self.sign(adapter, "2", 2, INITIAL_PIH)
        self.assertEqual(adapter.submit({}, gap).kind, Outcome.REJECTED)
        self.assertEqual(adapter.submit({}, wrong).kind, Outcome.REJECTED)
