"""Printing an invoice: the PDF the customer gets, drawn from the XML ZATCA holds."""

from __future__ import annotations

import re
from typing import Optional

from invoices.errors import InvoiceError
from invoices.models import Invoice
from zatca import get_adapter
from zatca.base import ZatcaAdapter


class NotPrintable(InvoiceError):
    """This invoice may not be handed to a customer yet."""


def check_printable(invoice: Invoice) -> None:
    """Raise NotPrintable unless the invoice may be shown to a customer in its current state.

    A simplified invoice is a receipt: it is handed over at the sale and reported to ZATCA afterwards, so it can be
    printed while it is still waiting. A standard invoice is shared only once ZATCA has cleared it, and what is printed
    is ZATCA's stamped copy. A rejected invoice is never printed, whatever its type.
    """
    if invoice.status == Invoice.Status.REJECTED:
        raise NotPrintable("ZATCA rejected this invoice, so it cannot be printed. Issue a corrected one.")
    if invoice.invoice_type == "standard":
        if invoice.status != Invoice.Status.REPORTED:
            raise NotPrintable(f"A standard invoice is shared only once ZATCA has cleared it. This one is {invoice.status}.")
        if not invoice.cleared_xml:
            raise NotPrintable("ZATCA cleared this invoice but its stamped copy was not stored, so it cannot be printed.")


def render_invoice_pdf(invoice: Invoice, adapter: Optional[ZatcaAdapter] = None) -> bytes:
    check_printable(invoice)
    adapter = adapter or get_adapter()
    cleared = bool(invoice.cleared_xml)
    return adapter.render_pdf(invoice.cleared_xml or invoice.xml, cleared)


def pdf_filename(invoice: Invoice) -> str:
    """The invoice number made safe for a header: letters, digits, dot, dash and underscore only."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", invoice.number).strip("-.")[:100]
    return f"{safe or invoice.uuid}.pdf"
