from django.core.management.base import BaseCommand, CommandError

from units.models import ApiKey, Unit


class Command(BaseCommand):
    help = "Create an API key for a unit. The key is printed once and cannot be shown again."

    def add_arguments(self, parser):
        parser.add_argument("--unit", type=int, required=True)
        parser.add_argument("--name", default="default")

    def handle(self, *args, **options):
        try:
            unit = Unit.objects.get(pk=options["unit"])
        except Unit.DoesNotExist as error:
            raise CommandError("No such unit.") from error
        _, raw = ApiKey.create_for(unit, options["name"])
        self.stdout.write(f"API key for {unit} (copy it now, it is not stored):\n")
        self.stdout.write(self.style.SUCCESS(raw))
