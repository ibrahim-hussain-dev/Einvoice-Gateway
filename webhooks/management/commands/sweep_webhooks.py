from django.core.management.base import BaseCommand

from webhooks.services import sweep_due_deliveries


class Command(BaseCommand):
    help = "Queue every webhook message that is due (the next attempt of a failed one, or one the queue lost). Celery beat does this every minute."

    def handle(self, *args, **options):
        self.stdout.write(f"Queued {sweep_due_deliveries()} webhook message(s).")
