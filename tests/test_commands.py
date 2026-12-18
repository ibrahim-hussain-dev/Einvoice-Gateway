from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings

from invoices.models import Invoice
from tests.helpers import TEST_KEY
from units.models import Unit


@override_settings(CREDENTIALS_ENCRYPTION_KEY=TEST_KEY, ZATCA_ADAPTER="tests.offline.OfflineLibraryAdapter")
class CommandTests(TestCase):
    def test_onboard_then_demo_flow(self):
        out = StringIO()
        call_command("onboard_sandbox_unit", "--name", "Demo", stdout=out)
        unit = Unit.objects.get()
        self.assertEqual(unit.name, "Demo")
        self.assertEqual(unit.chain.icv, 0)

        out = StringIO()
        call_command("demo_flow", "--unit", str(unit.pk), "--count", "3", stdout=out)
        self.assertEqual(list(Invoice.objects.order_by("icv").values_list("icv", "status")), [(1, "reported"), (2, "reported"), (3, "reported")])
        self.assertIn("reported", out.getvalue())

        call_command("demo_flow", "--unit", str(unit.pk), "--count", "2", stdout=StringIO())
        self.assertEqual(Invoice.objects.count(), 5)
        self.assertEqual(list(Invoice.objects.order_by("icv").values_list("icv", flat=True)), [1, 2, 3, 4, 5])
