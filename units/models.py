import hashlib
import secrets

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


class ApiKey(models.Model):
    """A credential for one unit. Only a hash is stored; the key itself is shown once, when it is created."""

    PREFIX = "egw_"

    unit = models.ForeignKey(Unit, on_delete=models.CASCADE, related_name="api_keys")
    name = models.CharField(max_length=100)
    prefix = models.CharField(max_length=16)  # first characters of the key, so a person can tell keys apart
    key_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"{self.name} ({self.prefix}...)"

    @staticmethod
    def hash_key(raw: str) -> str:
        # The key is 256 random bits, so a plain SHA-256 is enough: there is nothing to guess or brute-force.
        return hashlib.sha256(raw.encode()).hexdigest()

    @classmethod
    def create_for(cls, unit: "Unit", name: str) -> tuple["ApiKey", str]:
        """Returns (api_key, raw_key). The raw key cannot be recovered later."""
        raw = cls.PREFIX + secrets.token_urlsafe(32)
        return cls.objects.create(unit=unit, name=name, prefix=raw[:12], key_hash=cls.hash_key(raw)), raw
