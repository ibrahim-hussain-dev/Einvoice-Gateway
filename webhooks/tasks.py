from celery import shared_task

from webhooks.services import deliver, sweep_due_deliveries


@shared_task(name="webhooks.tasks.deliver_webhook_task")
def deliver_webhook_task(delivery_id: int) -> str:
    delivery = deliver(delivery_id)
    return delivery.status if delivery else "skipped"


@shared_task(name="webhooks.tasks.sweep_deliveries_task")
def sweep_deliveries_task() -> int:
    return sweep_due_deliveries()
