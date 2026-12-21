"""The interface between the gateway and ZATCA, and the data that crosses it."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Any, Mapping, Optional, Protocol


class Outcome(str, Enum):
    """What ZATCA's answer means for the gateway, in the terms of PRD section 7.4."""

    REPORTED = "reported"  # accepted (200 or 202)
    REJECTED = "rejected"  # ZATCA judged the invoice and refused it. Never retried
    RETRY = "retry"  # no verdict (timeout, 429, 5xx, no connection). Send the same invoice again
    BLOCKED = "blocked"  # 401 or 403: the unit's credentials are the problem
    REVIEW = "review"  # an answer we do not understand (for example 409). A person decides


@dataclass(frozen=True)
class SignedInvoice:
    """A finished, signed invoice. Nothing about it changes after this point."""

    invoice_type: str  # "simplified" or "standard"
    kind: str  # "invoice", "credit" or "debit"
    number: str
    uuid: str
    icv: int
    pih: str
    hash: str
    qr: str
    xml: str
    date: str
    time: str
    total: Decimal = Decimal("0")  # payable amount including VAT, always positive (a credit note's total is what it takes off)


@dataclass(frozen=True)
class SubmitOutcome:
    kind: Outcome
    http_status: Optional[int] = None
    errors: tuple[Mapping[str, Any], ...] = ()
    warnings: tuple[Mapping[str, Any], ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict)
    cleared_xml: Optional[str] = None


class AdapterError(Exception):
    pass


class InvalidInvoiceError(AdapterError):
    """The data cannot become a valid invoice. Nothing was signed."""

    def __init__(self, message: str, details: Optional[list[Mapping[str, Any]]] = None) -> None:
        super().__init__(message)
        self.details = list(details or [])


class PdfError(AdapterError):
    """The invoice could not be printed. The XML was unreadable or the layout failed."""


class ZatcaAdapter(Protocol):
    def onboard(self) -> dict[str, str]:
        """Register a new unit with ZATCA. Returns the credentials to store (encrypted)."""

    def sign(self, credentials: Mapping[str, str], payload: Mapping[str, Any], icv: int, pih: str) -> SignedInvoice:
        """Build and sign one invoice with the counter and previous hash the gateway gives it. Sends nothing."""

    def submit(self, credentials: Mapping[str, str], invoice: SignedInvoice) -> SubmitOutcome:
        """Send a signed invoice. Never raises for ZATCA's answer: it returns an Outcome."""

    def render_pdf(self, xml: str, cleared: bool) -> bytes:
        """The printed invoice: a PDF/A-3 with `xml` embedded. `cleared` says `xml` is ZATCA's stamped copy. Sends nothing."""
