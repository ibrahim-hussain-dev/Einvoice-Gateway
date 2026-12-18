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
