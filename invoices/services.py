"""Issuing an invoice: take the next counter, sign, store, all in one database transaction."""

from __future__ import annotations

import hashlib
import json
import logging
from functools import partial
from typing import Any, Mapping, Optional

from decimal import Decimal

from django.db import transaction
from django.db.models import Sum

from invoices.errors import (
    ChainIntegrityError,
    CreditExceedsOriginal,
    DuplicateInvoiceNumber,
    IdempotencyConflict,
    InvalidInvoice,
    OriginalInvoiceError,
    OriginalInvoiceNotFound,
    OriginalInvoiceNotReported,
)
from invoices.models import Invoice
from units.models import ChainHead, Unit
from zatca import get_adapter
from zatca.base import InvalidInvoiceError, ZatcaAdapter

logger = logging.getLogger(__name__)

#: Set by the gateway, never by the caller.
GATEWAY_FIELDS = ("icv", "pih", "uuid")


def fingerprint(payload: Mapping[str, Any]) -> str:
    """Identifies a request, so the same idempotency key with a different body can be refused."""
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _find_original(unit: Unit, number: str) -> Invoice:
    """The invoice a note adjusts. It must be this unit's own, an invoice (not another note) and accepted by ZATCA."""
    original = Invoice.objects.filter(unit=unit, number=number).first()
    if original is None:
        raise OriginalInvoiceNotFound(f"original_invoice {number!r} is not an invoice of this unit.")
    if original.kind != "invoice":
        raise OriginalInvoiceNotFound(f"original_invoice {number!r} is itself a {original.kind} note. A note adjusts an invoice.")
    if original.status != Invoice.Status.REPORTED:
        raise OriginalInvoiceNotReported(f"Invoice {number!r} is {original.status}, not accepted by ZATCA. A note can only adjust an accepted invoice.")
    return original


def _check_credit_cap(original: Invoice, new_total: Decimal) -> None:
    """Credit notes together may not take off more than was invoiced (the invoice plus its debit notes).

    A note ZATCA refused does not count. One still waiting for an answer does, because it may be accepted.
    Runs while the unit's chain head is locked, so two notes cannot both pass by looking at the same totals.
    """
    if original.total is None:
        raise OriginalInvoiceError(f"The total of invoice {original.number!r} was not recorded, so a credit note cannot be checked against it.")
    live = Invoice.objects.filter(original=original).exclude(status=Invoice.Status.REJECTED)
    credited = live.filter(kind="credit").aggregate(t=Sum("total"))["t"] or Decimal("0")
    debited = live.filter(kind="debit").aggregate(t=Sum("total"))["t"] or Decimal("0")
    allowed = original.total + debited
    if credited + new_total > allowed:
        raise CreditExceedsOriginal(
            f"Credit notes would take off {credited + new_total} SAR from invoice {original.number!r}, "
            f"which was invoiced for {allowed} SAR (already credited {credited}, this note {new_total})."
        )


def issue_invoice(
    unit: Unit,
    idempotency_key: str,
    payload: Mapping[str, Any],
    *,
    adapter: Optional[ZatcaAdapter] = None,
    dispatch: bool = True,
) -> tuple[Invoice, bool]:
    """Sign one invoice as the next link in the unit's chain.

    Returns (invoice, created). Sending the same idempotency key and body again returns the
    same invoice with created=False and does not use another counter. If anything fails,
    the transaction rolls back: no invoice is stored and the counter is not used.
    """
    key = str(idempotency_key or "").strip()
    if not key or len(key) > 128:
        raise InvalidInvoice("An idempotency key of 1 to 128 characters is required.")
    if not isinstance(payload, Mapping):
        raise InvalidInvoice("The invoice must be an object.")
    set_by_gateway = [name for name in GATEWAY_FIELDS if name in payload]
    if set_by_gateway:
        raise InvalidInvoice(f"{', '.join(set_by_gateway)} are set by the gateway and cannot be sent.")
    number = str(payload.get("number") or "").strip()
    if not number:
        raise InvalidInvoice("number is required.")

    adapter = adapter or get_adapter()
    request_fingerprint = fingerprint(payload)

    with transaction.atomic():
        # Everything below runs while this row is locked. Requests for the same unit wait here, in turn.
        head = ChainHead.objects.select_for_update().get(unit=unit)

        existing = Invoice.objects.filter(unit=unit, idempotency_key=key).first()
        if existing is not None:
            if existing.request_fingerprint != request_fingerprint:
                raise IdempotencyConflict(f"Idempotency key {key!r} was already used with a different invoice.")
            return existing, False
        if Invoice.objects.filter(unit=unit, number=number).exists():
            raise DuplicateInvoiceNumber(f"Invoice number {number!r} already exists for this unit.")

        original = None
        original_number = str(payload.get("original_invoice") or "").strip()
        if payload.get("kind") in ("credit", "debit") and original_number:
            original = _find_original(unit, original_number)

        icv = head.icv + 1
        try:
            signed = adapter.sign(unit.get_credentials(), payload, icv, head.last_hash)
        except InvalidInvoiceError as error:
            raise InvalidInvoice(str(error), error.details) from error
        if signed.icv != icv or signed.pih != head.last_hash:
            raise ChainIntegrityError(f"Signer returned counter {signed.icv} for {icv}, or a different previous hash.")

        if original is not None and signed.kind == "credit":
            _check_credit_cap(original, signed.total)

        invoice = Invoice.objects.create(
            unit=unit,
            idempotency_key=key,
            request_fingerprint=request_fingerprint,
            number=signed.number,
            invoice_type=signed.invoice_type,
            kind=signed.kind,
            uuid=signed.uuid,
            icv=signed.icv,
            pih=signed.pih,
            invoice_hash=signed.hash,
            qr=signed.qr,
            xml=signed.xml,
            issue_date=signed.date,
            issue_time=signed.time,
            total=signed.total,
            original=original,
            reason=str(payload.get("reason") or "").strip() if original is not None else "",
        )
        head.icv = signed.icv
        head.last_hash = signed.hash
        head.save(update_fields=["icv", "last_hash"])

        if dispatch:
            transaction.on_commit(partial(enqueue_report, invoice.pk))
    return invoice, True


def enqueue_report(invoice_id: int) -> None:
    """Hand the invoice to a worker. If the queue is down the invoice stays pending and the sweep finds it."""
    try:
        from reporting.tasks import report_invoice_task

        report_invoice_task.delay(invoice_id)
    except Exception:  # noqa: BLE001 - a queue failure must never undo a committed invoice
        logger.exception("Could not queue invoice %s; the sweep will pick it up", invoice_id)
