import logging

from celery import shared_task
from celery.exceptions import MaxRetriesExceededError

from invoices.models import Invoice
from reporting.services import report_invoice, sweep_pending

logger = logging.getLogger(__name__)


def backoff_seconds(attempts: int) -> int:
    """30s, 1m, 2m, 4m ... up to one hour."""
    return min(30 * 2 ** max(attempts - 1, 0), 3600)


@shared_task(bind=True, max_retries=8, name="reporting.tasks.report_invoice_task")
def report_invoice_task(self, invoice_id: int) -> str:
    invoice = report_invoice(invoice_id)
    if invoice.status == Invoice.Status.RETRYING:
        try:
            raise self.retry(countdown=backoff_seconds(invoice.attempts))
        except MaxRetriesExceededError:
            logger.warning("invoice %s still not reported after %s attempts; the sweep will keep trying", invoice_id, invoice.attempts)
    return invoice.status


@shared_task(name="reporting.tasks.sweep_pending_task")
def sweep_pending_task() -> int:
    return sweep_pending()
