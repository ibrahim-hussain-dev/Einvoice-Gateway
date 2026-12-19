from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from units.models import ApiKey


class Command(BaseCommand):
    help = "Revoke an API key by id (see list_api_keys). It stops working on the next request."

    def add_arguments(self, parser):
        parser.add_argument("--id", type=int, required=True)

    def handle(self, *args, **options):
        try:
            key = ApiKey.objects.get(pk=options["id"])
        except ApiKey.DoesNotExist as error:
            raise CommandError("No such API key. Run list_api_keys to see the ids.") from error
        if key.revoked_at:
            self.stdout.write(f"{key} was already revoked on {key.revoked_at:%Y-%m-%d %H:%M} UTC.")
            return
        key.revoked_at = timezone.now()
        key.save(update_fields=["revoked_at"])
        self.stdout.write(self.style.SUCCESS(f"Revoked {key}."))
