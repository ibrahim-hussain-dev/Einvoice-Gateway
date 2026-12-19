"""Sending signed invoices to ZATCA and recording what came back."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Optional

from django.db import transaction
from django.utils import timezone

from invoices.models import Invoice
from invoices.services import enqueue_report
from zatca import get_adapter
from zatca.base import Outcome, SignedInvoice, ZatcaAdapter

logger = logging.getLogger(__name__)

STATUS_FOR_OUTCOME = {
    Outcome.REPORTED: Invoice.Status.REPORTED,
    Outcome.REJECTED: Invoice.Status.REJECTED,
    Outcome.RETRY: Invoice.Status.RETRYING,
    Outcome.BLOCKED: Invoice.Status.BLOCKED,
    Outcome.REVIEW: Invoice.Status.REVIEW,
}


def signed_from(invoice: Invoice) -> SignedInvoice:
    """The stored invoice exactly as it was signed. A retry never re-signs."""
    return SignedInvoice(
        invoice_type=invoice.invoice_type,
        kind=invoice.kind,
        number=invoice.number,
        uuid=str(invoice.uuid),
        icv=invoice.icv,
        pih=invoice.pih,
        hash=invoice.invoice_hash,
        qr=invoice.qr,
        xml=invoice.xml,
        date=invoice.issue_date,
        time=invoice.issue_time,
    )


def _queue_webhooks(invoice: Invoice) -> None:
    """Tell the merchant's endpoints about the new status. Saved in the same transaction as the status itself.

    A problem here must never stop the status from being saved, hence the savepoint and the catch-all.
    """
    from webhooks.services import queue_invoice_event

    try:
        with transaction.atomic():
            queue_invoice_event(invoice)
    except Exception:  # noqa: BLE001
        logger.exception("Could not create webhook messages for invoice %s", invoice.pk)


def report_invoice(invoice_id: int, adapter: Optional[ZatcaAdapter] = None) -> Invoice:
    """Send one invoice and store the answer. Invoices that already have a final answer are left alone."""
    invoice = Invoice.objects.select_related("unit").get(pk=invoice_id)
    if invoice.status not in Invoice.SENDABLE:
        return invoice

    adapter = adapter or get_adapter()
    # The request runs outside any database transaction or lock. Sending the same invoice twice is safe.
    outcome = adapter.submit(invoice.unit.get_credentials(), signed_from(invoice))

    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().get(pk=invoice_id)
        if invoice.status not in Invoice.SENDABLE:  # another worker finished first
            return invoice
        invoice.attempts += 1
        invoice.status = STATUS_FOR_OUTCOME[outcome.kind]
        invoice.last_http_status = outcome.http_status
        invoice.last_response = {"errors": list(outcome.errors), "warnings": list(outcome.warnings), "raw": dict(outcome.raw)}
        if outcome.kind is Outcome.REPORTED:
            invoice.reported_at = timezone.now()
            invoice.cleared_xml = outcome.cleared_xml or ""
        invoice.save()
        _queue_webhooks(invoice)

    logger.info("invoice %s (counter %s): %s after %s attempt(s)", invoice.number, invoice.icv, invoice.status, invoice.attempts)
    return invoice


def sweep_pending(older_than_seconds: int = 300) -> int:
    """Queue every invoice that is still waiting, for example after a worker crash or a queue outage."""
    from reporting.tasks import report_invoice_task

    cutoff = timezone.now() - timedelta(seconds=older_than_seconds)
    ids = list(Invoice.objects.filter(status__in=Invoice.SENDABLE, updated_at__lt=cutoff).values_list("pk", flat=True))
    for invoice_id in ids:
        report_invoice_task.delay(invoice_id)
    return len(ids)


class NotRetryable(Exception):
    """Only invoices stopped by a fixable problem (blocked or review) can be sent again by hand."""


def requeue_invoice(invoice_id: int) -> Invoice:
    """Put a blocked or review invoice back in the queue. The signed content is untouched.

    A rejected invoice is never resent: ZATCA judged it. The fix is a new, corrected invoice.
    """
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().get(pk=invoice_id)
        if invoice.status not in (Invoice.Status.BLOCKED, Invoice.Status.REVIEW):
            raise NotRetryable(f"An invoice that is {invoice.status} cannot be retried by hand.")
        invoice.status = Invoice.Status.PENDING
        invoice.save(update_fields=["status", "updated_at"])
        transaction.on_commit(lambda: enqueue_report(invoice.pk))
    return invoice
