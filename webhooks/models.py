import secrets
import uuid

from django.db import models

from invoices.models import Invoice
from units.crypto import decrypt_json, encrypt_json
from units.models import Unit


class WebhookEndpoint(models.Model):
    """A URL of the merchant that the gateway calls when an invoice gets its final answer."""

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    unit = models.ForeignKey(Unit, on_delete=models.CASCADE, related_name="webhook_endpoints")
    url = models.URLField(max_length=500)
    secret_encrypted = models.TextField()  # the signing secret: encrypted because every delivery needs it in clear text
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    disabled_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"{self.url} ({'active' if self.active else 'deleted'})"

    def get_secret(self) -> str:
        return decrypt_json(self.secret_encrypted)["secret"]

    @classmethod
    def create_for(cls, unit: Unit, url: str) -> tuple["WebhookEndpoint", str]:
        """Returns (endpoint, secret). The secret is shown to the merchant once, when the endpoint is created."""
        secret = "whsec_" + secrets.token_urlsafe(32)
        return cls.objects.create(unit=unit, url=url, secret_encrypted=encrypt_json({"secret": secret})), secret


class WebhookDelivery(models.Model):
    """One message to one endpoint. Created in the same transaction as the invoice's final status (an outbox)."""

    class Status(models.TextChoices):
        PENDING = "pending", "Waiting to be sent, or waiting for the next attempt"
        DELIVERED = "delivered", "The endpoint answered with 2xx"
        FAILED = "failed", "Gave up"

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    endpoint = models.ForeignKey(WebhookEndpoint, on_delete=models.CASCADE, related_name="deliveries")
    invoice = models.ForeignKey(Invoice, on_delete=models.SET_NULL, null=True, blank=True, related_name="webhook_deliveries")
    event = models.CharField(max_length=40)  # invoice.reported, invoice.rejected, invoice.blocked, invoice.review, ping
    payload = models.JSONField()  # exactly what is sent, frozen when the event happened

    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField()
    last_http_status = models.PositiveIntegerField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            # One message per endpoint, invoice and event. (A ping has no invoice, so pings are not limited.)
            models.UniqueConstraint(fields=["endpoint", "invoice", "event"], name="webhook_one_delivery_per_event"),
        ]
        indexes = [models.Index(fields=["status", "next_attempt_at"], name="webhook_due_idx")]

    def __str__(self) -> str:
        return f"{self.event} -> {self.endpoint_id} ({self.status})"
