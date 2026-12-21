from typing import Any, Optional


class InvoiceError(Exception):
    pass


class InvalidInvoice(InvoiceError):
    """The request cannot become a valid invoice. Nothing was stored and the chain did not move."""

    def __init__(self, message: str, details: Optional[list[Any]] = None) -> None:
        super().__init__(message)
        self.details = list(details or [])


class IdempotencyConflict(InvoiceError):
    """The same idempotency key was used again with a different request."""


class DuplicateInvoiceNumber(InvoiceError):
    """The unit already has an invoice with this number, under another idempotency key."""


class ChainIntegrityError(InvoiceError):
    """The signer did not use the counter and previous hash it was given. Never ignore this."""


class OriginalInvoiceError(InvoiceError):
    """A credit or debit note points at an invoice it may not adjust. Nothing was stored and the chain did not move."""

    code = "invalid_original_invoice"
    http_status = 400


class OriginalInvoiceNotFound(OriginalInvoiceError):
    """The invoice named in original_invoice does not exist for this unit, or is itself a note."""


class OriginalInvoiceNotReported(OriginalInvoiceError):
    """The original is not accepted by ZATCA (yet). A note can only adjust an accepted invoice."""

    code = "original_not_reported"
    http_status = 409


class CreditExceedsOriginal(OriginalInvoiceError):
    """Credit notes would take off more than was invoiced."""

    code = "credit_exceeds_original"
    http_status = 409
