from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase, override_settings

from tests.helpers import make_unit, with_key
from units.models import Unit


@with_key
class CredentialsTests(TestCase):
    def test_round_trip_and_not_stored_in_clear(self):
        unit = make_unit()
        raw = Unit.objects.get(pk=unit.pk).credentials_encrypted
        self.assertNotIn("private_key", raw)
        self.assertNotIn('"s"', raw)
        self.assertEqual(unit.get_credentials()["secret"], "s")

    def test_new_unit_starts_with_empty_chain(self):
        unit = make_unit()
        self.assertEqual(unit.chain.icv, 0)

    def test_missing_key_is_a_clear_error(self):
        unit = make_unit()
        with override_settings(CREDENTIALS_ENCRYPTION_KEY=""):
            with self.assertRaisesMessage(ImproperlyConfigured, "CREDENTIALS_ENCRYPTION_KEY is not set"):
                unit.get_credentials()

    def test_wrong_key_cannot_read(self):
        from cryptography.fernet import Fernet, InvalidToken

        unit = make_unit()
        with override_settings(CREDENTIALS_ENCRYPTION_KEY=Fernet.generate_key().decode()):
            with self.assertRaises(InvalidToken):
                unit.get_credentials()
