from django.db import models

from units.models import Unit


class Invoice(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Signed, not yet sent"
        RETRYING = "retrying", "Sent without a verdict, will be sent again"
        REPORTED = "reported", "Accepted by ZATCA (reported or cleared)"
        REJECTED = "rejected", "Refused by ZATCA. Never retried"
        BLOCKED = "blocked", "Credentials refused (401/403)"
        REVIEW = "review", "Unexpected answer. Needs a person"

    SENDABLE = (Status.PENDING, Status.RETRYING)

    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name="invoices")
    idempotency_key = models.CharField(max_length=128)
    request_fingerprint = models.CharField(max_length=64)

    # What was signed. These never change after the row is created.
    number = models.CharField(max_length=127)
    invoice_type = models.CharField(max_length=10)
    kind = models.CharField(max_length=10)
    uuid = models.UUIDField(unique=True)
    icv = models.PositiveIntegerField()
    pih = models.CharField(max_length=255)
    invoice_hash = models.CharField(max_length=255)
    qr = models.TextField()
    xml = models.TextField()
    issue_date = models.CharField(max_length=10)
    issue_time = models.CharField(max_length=8)
    total = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, help_text="Payable amount including VAT. Empty only for rows created before the gateway recorded it and whose XML could not be read.")

    # Credit and debit notes: which invoice they adjust, and why.
    original = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="notes")
    reason = models.TextField(blank=True)

    # What happened when we sent it.
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveIntegerField(default=0)
    last_http_status = models.PositiveIntegerField(null=True, blank=True)
    last_response = models.JSONField(default=dict, blank=True)
    cleared_xml = models.TextField(blank=True)
    reported_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["unit_id", "icv"]
        constraints = [
            models.UniqueConstraint(fields=["unit", "icv"], name="invoice_unique_counter_per_unit"),
            models.UniqueConstraint(fields=["unit", "idempotency_key"], name="invoice_unique_key_per_unit"),
            models.UniqueConstraint(fields=["unit", "number"], name="invoice_unique_number_per_unit"),
            models.CheckConstraint(condition=models.Q(icv__gte=1), name="invoice_icv_positive"),
        ]
        indexes = [models.Index(fields=["status", "updated_at"], name="invoice_status_updated_idx")]

    def __str__(self) -> str:
        return f"{self.number} (counter {self.icv}, {self.status})"
