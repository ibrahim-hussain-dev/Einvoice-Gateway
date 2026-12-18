from cryptography.fernet import Fernet
from django.test import override_settings

from units.services import create_unit

TEST_KEY = Fernet.generate_key().decode()
with_key = override_settings(CREDENTIALS_ENCRYPTION_KEY=TEST_KEY)


def make_unit(name: str = "Test unit"):
    return create_unit(name, "399999999900003", {"certificate": "c", "secret": "s", "private_key": "k"})


def payload(number: str, **extra):
    return {"type": "simplified", "number": number, "items": [{"name": "Consulting service", "quantity": 1, "unit_price": 100}], **extra}
