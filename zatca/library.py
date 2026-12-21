"""Adapter for zatca-tools-sdk. The only module that imports it."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Mapping, Optional

from zatca_tools import Invoice, InvoiceDesign, Zatca, ZatcaToolsError
from zatca_tools.errors import PdfError as LibraryPdfError
from zatca_tools.pdf import render as render_library_pdf
from zatca_tools import ValidationError as LibraryValidationError

from .base import InvalidInvoiceError, Outcome, PdfError, SignedInvoice, SubmitOutcome


def _messages(items) -> tuple[dict[str, Any], ...]:
    return tuple({"code": m.code, "message": m.message} for m in items)


def outcome_from_result(result) -> SubmitOutcome:
    """Turn the library's SubmissionResult into one of our outcomes (PRD section 7.4)."""
    common = dict(
        http_status=result.http_status,
        errors=_messages(result.errors),
        warnings=_messages(result.warnings),
        raw=dict(result.raw),
    )
    if result.success:
        return SubmitOutcome(Outcome.REPORTED, cleared_xml=result.cleared_xml, **common)
    if result.status in ("NOT_REPORTED", "NOT_CLEARED"):
        return SubmitOutcome(Outcome.REJECTED, **common)
    if result.status in ("NOT_SENT", "UNKNOWN"):
        return SubmitOutcome(Outcome.RETRY, **common)

    # FAILED: ZATCA refused the request, not the invoice. What it means depends on the HTTP status.
    status = result.http_status
    if status in (401, 403):
        return SubmitOutcome(Outcome.BLOCKED, **common)
    if status is None or status in (303, 429) or status >= 500:
        return SubmitOutcome(Outcome.RETRY, **common)
    return SubmitOutcome(Outcome.REVIEW, **common)  # 409 and any other 4xx: do not guess


class LibraryAdapter:
    def __init__(self, environment: str = "sandbox", http_client: Optional[Any] = None) -> None:
        if environment != "sandbox":
            raise ValueError("This project only talks to the ZATCA sandbox.")
        self.environment = environment
        self._http_client = http_client

    def _client(self, credentials: Optional[Mapping[str, str]] = None) -> Zatca:
        return Zatca(self.environment, credentials=dict(credentials) if credentials else None, http_client=self._http_client)

    def onboard(self) -> dict[str, str]:
        return self._client().onboard().export()

    def sign(self, credentials, payload, icv, pih) -> SignedInvoice:
        try:
            invoice = self._client(credentials).create_invoice({**payload, "icv": icv, "pih": pih})
        except LibraryValidationError as error:
            raise InvalidInvoiceError(str(error), [dict(e) for e in error.errors]) from error
        return SignedInvoice(
            invoice_type=invoice.type,
            kind=invoice.kind,
            number=invoice.number,
            uuid=invoice.uuid,
            icv=invoice.icv,
            pih=invoice.pih,
            hash=invoice.hash,
            qr=invoice.qr,
            xml=invoice.xml,
            date=invoice.date,
            time=invoice.time,
            total=Decimal(str(invoice.totals["total"])).quantize(Decimal("0.01")),
        )

    def submit(self, credentials, invoice: SignedInvoice) -> SubmitOutcome:
        rebuilt = Invoice(
            type=invoice.invoice_type,
            kind=invoice.kind,
            number=invoice.number,
            uuid=invoice.uuid,
            icv=invoice.icv,
            pih=invoice.pih,
            date=invoice.date,
            time=invoice.time,
            hash=invoice.hash,
            qr=invoice.qr,
            xml=invoice.xml,
        )
        try:
            result = self._client(credentials).submit(rebuilt)
        except ZatcaToolsError as error:
            # The request could not even be made (for example unreadable credentials): not retryable.
            return SubmitOutcome(Outcome.REVIEW, errors=({"code": error.code, "message": str(error)},))
        return outcome_from_result(result)

    def render_pdf(self, xml: str, cleared: bool) -> bytes:
        # Drawn from the XML alone, so the printed figures are the ones ZATCA holds. The library's own mark is left off:
        # this is the merchant's invoice. The fonts ship inside the library, so nothing has to be installed in the image.
        try:
            return render_library_pdf(xml, InvoiceDesign(zatca_tools_mark=False), cleared=cleared)
        except LibraryPdfError as error:
            raise PdfError(str(error)) from error
