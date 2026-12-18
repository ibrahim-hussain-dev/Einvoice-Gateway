"""Encrypts what must not sit in the database in clear text: each unit's private key and secret."""

import json
from typing import Any, Mapping

from cryptography.fernet import Fernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

KEY_HELP = 'Generate one with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'


def _fernet() -> Fernet:
    key = settings.CREDENTIALS_ENCRYPTION_KEY
    if not key:
        raise ImproperlyConfigured(f"CREDENTIALS_ENCRYPTION_KEY is not set. {KEY_HELP}")
    try:
        return Fernet(key)
    except ValueError as error:
        raise ImproperlyConfigured(f"CREDENTIALS_ENCRYPTION_KEY is not a valid key. {KEY_HELP}") from error


def encrypt_json(data: Mapping[str, Any]) -> str:
    return _fernet().encrypt(json.dumps(dict(data)).encode()).decode()


def decrypt_json(token: str) -> dict[str, Any]:
    return json.loads(_fernet().decrypt(token.encode()))
