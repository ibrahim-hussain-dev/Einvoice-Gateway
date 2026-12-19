from io import StringIO

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from tests.helpers import make_unit, with_key
from units.models import ApiKey


@with_key
@override_settings(ZATCA_ADAPTER="zatca.fake.FakeAdapter")
class ApiKeyCommandTests(TestCase):
    def setUp(self):
        self.unit = make_unit("A")
        self.row, self.raw = ApiKey.create_for(self.unit, "laptop")
        self.client = APIClient()

    def status_with(self, raw):
        return self.client.get("/v1/invoices", HTTP_AUTHORIZATION=f"Bearer {raw}").status_code

    def test_revoked_key_stops_working_at_once_and_other_keys_keep_working(self):
        _, other_raw = ApiKey.create_for(self.unit, "ci")
        self.assertEqual(self.status_with(self.raw), 200)

        out = StringIO()
        call_command("revoke_api_key", "--id", str(self.row.pk), stdout=out)

        self.assertIn("Revoked", out.getvalue())
        self.assertEqual(self.status_with(self.raw), 401)
        self.assertEqual(self.status_with(other_raw), 200)
        self.row.refresh_from_db()
        self.assertIsNotNone(self.row.revoked_at)

    def test_revoking_twice_keeps_the_first_time(self):
        call_command("revoke_api_key", "--id", str(self.row.pk), stdout=StringIO())
        self.row.refresh_from_db()
        first = self.row.revoked_at

        out = StringIO()
        call_command("revoke_api_key", "--id", str(self.row.pk), stdout=out)

        self.assertIn("already revoked", out.getvalue())
        self.row.refresh_from_db()
        self.assertEqual(self.row.revoked_at, first)

    def test_unknown_id_is_an_error(self):
        with self.assertRaises(CommandError):
            call_command("revoke_api_key", "--id", "99999", stdout=StringIO())

    def test_list_shows_status_but_never_the_key_or_its_hash(self):
        revoked, _ = ApiKey.create_for(self.unit, "old")
        call_command("revoke_api_key", "--id", str(revoked.pk), stdout=StringIO())

        out = StringIO()
        call_command("list_api_keys", stdout=out)
        text = out.getvalue()

        self.assertIn("laptop", text)
        self.assertIn("active", text)
        self.assertIn("revoked", text)
        self.assertIn(self.row.prefix, text)
        self.assertNotIn(self.raw, text)
        self.assertNotIn(self.row.key_hash, text)

    def test_list_can_be_limited_to_one_unit(self):
        other = make_unit("B")
        ApiKey.create_for(other, "other-unit-key")

        out = StringIO()
        call_command("list_api_keys", "--unit", str(self.unit.pk), stdout=out)

        self.assertIn("laptop", out.getvalue())
        self.assertNotIn("other-unit-key", out.getvalue())

    def test_list_with_no_keys(self):
        ApiKey.objects.all().delete()
        out = StringIO()
        call_command("list_api_keys", stdout=out)
        self.assertIn("No API keys", out.getvalue())
