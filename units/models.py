from django.db import models

from .crypto import decrypt_json, encrypt_json


class Unit(models.Model):
    """One EGS unit: one ZATCA identity with its own signing key and its own invoice chain."""

    name = models.CharField(max_length=200)
    vat_number = models.CharField(max_length=15)
    environment = models.CharField(max_length=20, default="sandbox")
    credentials_encrypted = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.name} ({self.vat_number})"

    def set_credentials(self, credentials: dict) -> None:
        self.credentials_encrypted = encrypt_json(credentials)

    def get_credentials(self) -> dict:
        return decrypt_json(self.credentials_encrypted) if self.credentials_encrypted else {}


class ChainHead(models.Model):
    """Where a unit's chain stands: the last counter handed out and the hash of that invoice.

    This row is the only place the next counter comes from. It is locked with
    SELECT ... FOR UPDATE while an invoice is signed, so two requests can never
    get the same counter.
    """

    unit = models.OneToOneField(Unit, on_delete=models.CASCADE, related_name="chain")
    icv = models.PositiveIntegerField(default=0)
    last_hash = models.CharField(max_length=255)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(icv__gte=0), name="chainhead_icv_not_negative")]

    def __str__(self) -> str:
        return f"{self.unit_id}: counter {self.icv}"
