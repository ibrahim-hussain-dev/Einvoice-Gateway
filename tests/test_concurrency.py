import threading
from unittest import skipUnless

from django.db import connection, connections
from django.test import TransactionTestCase

from invoices.models import Invoice
from invoices.services import issue_invoice
from tests.helpers import make_unit, payload, with_key
from zatca.fake import FakeAdapter


def run_in_threads(count, work):
    errors, threads = [], []

    def target(i):
        try:
            work(i)
        except Exception as error:  # noqa: BLE001
            errors.append(error)
        finally:
            connections.close_all()

    for i in range(count):
        threads.append(threading.Thread(target=target, args=(i,)))
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return errors


@with_key
@skipUnless(connection.vendor == "postgresql", "row locking only exists on PostgreSQL")
class ConcurrencyTests(TransactionTestCase):
    def test_parallel_requests_never_share_a_counter_and_the_chain_stays_intact(self):
        unit = make_unit()
        adapter = FakeAdapter()
        threads, each = 8, 6

        def work(t):
            for n in range(each):
                number = f"T{t}-{n}"
                issue_invoice(unit, number, payload(number), adapter=adapter, dispatch=False)

        self.assertEqual(run_in_threads(threads, work), [])

        invoices = list(Invoice.objects.filter(unit=unit).order_by("icv"))
        self.assertEqual([i.icv for i in invoices], list(range(1, threads * each + 1)))  # no gap, no repeat
        for before, after in zip(invoices, invoices[1:]):
            self.assertEqual(after.pih, before.invoice_hash)
        unit.chain.refresh_from_db()
        self.assertEqual((unit.chain.icv, unit.chain.last_hash), (len(invoices), invoices[-1].invoice_hash))

    def test_the_same_request_sent_in_parallel_creates_one_invoice(self):
        unit = make_unit()
        adapter = FakeAdapter()
        results = []

        def work(_):
            invoice, created = issue_invoice(unit, "same-key", payload("SAME"), adapter=adapter, dispatch=False)
            results.append((invoice.pk, created))

        self.assertEqual(run_in_threads(8, work), [])
        self.assertEqual(Invoice.objects.filter(unit=unit).count(), 1)
        self.assertEqual(len({pk for pk, _ in results}), 1)
        self.assertEqual(sum(created for _, created in results), 1)
        unit.chain.refresh_from_db()
        self.assertEqual(unit.chain.icv, 1)
