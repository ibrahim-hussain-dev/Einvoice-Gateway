import uuid

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from invoices.errors import InvoiceError
from invoices.models import Invoice
from invoices.services import issue_invoice
from reporting.services import report_invoice
from units.models import Unit


class Command(BaseCommand):
    help = "Issue sample invoices for a unit and report them to the sandbox, one after the other, without a worker."

    def add_arguments(self, parser):
        parser.add_argument("--unit", type=int, required=True)
        parser.add_argument("--count", type=int, default=3)

    def handle(self, *args, **options):
        try:
            unit = Unit.objects.get(pk=options["unit"])
        except Unit.DoesNotExist as error:
            raise CommandError("No such unit. Create one with: python manage.py onboard_sandbox_unit") from error

        self.stdout.write(f"Database: {connection.vendor}. Unit: {unit}")
        run = uuid.uuid4().hex[:6]
        for i in range(1, options["count"] + 1):
            number = f"DEMO-{run}-{i}"
            payload = {"type": "simplified", "number": number, "items": [{"name": "Consulting service", "quantity": 1, "unit_price": 100}]}
            try:
                invoice, _ = issue_invoice(unit, idempotency_key=number, payload=payload, dispatch=False)
            except InvoiceError as error:
                raise CommandError(str(error)) from error
            report_invoice(invoice.pk)

        self.stdout.write(f"\n{'counter':<8}{'number':<22}{'status':<10}{'http':<6}{'hash':<14}previous hash")
        for inv in Invoice.objects.filter(unit=unit).order_by("-icv")[: options["count"] + 2][::-1]:
            self.stdout.write(f"{inv.icv:<8}{inv.number:<22}{inv.status:<10}{str(inv.last_http_status):<6}{inv.invoice_hash[:12]:<14}{inv.pih[:12]}")
