from django.core.management.base import BaseCommand

from reporting.services import sweep_pending


class Command(BaseCommand):
    help = "Queue every invoice that is still pending or retrying."

    def handle(self, *args, **options):
        self.stdout.write(f"Queued {sweep_pending(older_than_seconds=0)} invoice(s).")
