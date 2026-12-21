import re

import django.db.models.deletion
from decimal import Decimal, InvalidOperation
from django.db import migrations, models

PAYABLE = re.compile(r"<cbc:PayableAmount[^>]*>\s*([0-9]+(?:\.[0-9]+)?)\s*</cbc:PayableAmount>")


def fill_totals(apps, schema_editor):
    """Rows created before this migration did not record their total. It is in the signed XML."""
    Invoice = apps.get_model("invoices", "Invoice")
    for invoice in Invoice.objects.filter(total__isnull=True).only("id", "xml").iterator():
        match = PAYABLE.search(invoice.xml or "")
        if not match:
            continue
        try:
            total = Decimal(match.group(1)).quantize(Decimal("0.01"))
        except InvalidOperation:
            continue
        Invoice.objects.filter(pk=invoice.pk).update(total=total)


class Migration(migrations.Migration):
    dependencies = [("invoices", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="invoice",
            name="total",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=14, null=True, help_text="Payable amount including VAT. Empty only for rows created before the gateway recorded it and whose XML could not be read."),
        ),
        migrations.AddField(
            model_name="invoice",
            name="original",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="notes", to="invoices.invoice"),
        ),
        migrations.AddField(
            model_name="invoice",
            name="reason",
            field=models.TextField(blank=True),
        ),
        migrations.RunPython(fill_totals, migrations.RunPython.noop),
    ]
