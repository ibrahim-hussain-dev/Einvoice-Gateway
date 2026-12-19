from django.core.management.base import BaseCommand

from units.models import ApiKey


class Command(BaseCommand):
    help = "List API keys (id, unit, name, first characters, status). The keys themselves are never stored, so they cannot be shown."

    def add_arguments(self, parser):
        parser.add_argument("--unit", type=int, help="Only keys of this unit.")

    def handle(self, *args, **options):
        keys = ApiKey.objects.select_related("unit").order_by("id")
        if options["unit"]:
            keys = keys.filter(unit_id=options["unit"])
        if not keys:
            self.stdout.write("No API keys.")
            return
        self.stdout.write(f"{'ID':<5}{'UNIT':<7}{'NAME':<24}{'KEY STARTS WITH':<17}{'CREATED':<12}STATUS")
        for key in keys:
            status = f"revoked {key.revoked_at:%Y-%m-%d}" if key.revoked_at else "active"
            self.stdout.write(f"{key.pk:<5}{key.unit_id:<7}{key.name[:22]:<24}{key.prefix + '...':<17}{key.created_at:%Y-%m-%d}  {status}")
