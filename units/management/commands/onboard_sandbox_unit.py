from django.core.management.base import BaseCommand
from zatca_tools.models import SANDBOX_VAT

from units.services import create_unit
from zatca import get_adapter


class Command(BaseCommand):
    help = "Register a new unit with the ZATCA sandbox and store its credentials, encrypted."

    def add_arguments(self, parser):
        parser.add_argument("--name", default="Sandbox unit")

    def handle(self, *args, **options):
        self.stdout.write("Onboarding to the sandbox (CSR, compliance checks, production CSID)...")
        credentials = get_adapter().onboard()
        unit = create_unit(options["name"], SANDBOX_VAT, credentials)
        self.stdout.write(self.style.SUCCESS(f"Created unit {unit.pk}: {unit}"))
        self.stdout.write(f"Next: python manage.py demo_flow --unit {unit.pk}")
