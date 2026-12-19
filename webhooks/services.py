"""Creating webhook messages and sending them.

Delivery is at least once: a message can arrive twice (for example when the receiver answered after our timeout), so
receivers should use the delivery id in the body to ignore repeats.
"""

from __future__ import annotations

import json
import logging
import time
import uuid as uuid_lib
from datetime import timedelta
from functools import partial
from typing import Optional

import httpx
from django.db import transaction
from django.utils import timezone

from invoices.models import Invoice
from webhooks.models import WebhookDelivery, WebhookEndpoint
from webhooks.security import UnsafeUrl, check_url
from webhooks.signing import sign

logger = logging.getLogger(__name__)

TERMINAL = (Invoice.Status.REPORTED, Invoice.Status.REJECTED, Invoice.Status.BLOCKED, Invoice.Status.REVIEW)
MAX_ATTEMPTS = 8
LEASE_SECONDS = 300  # how long a delivery is reserved for the worker that took it, if that worker dies mid-send
TIMEOUT_SECONDS = 10


def backoff_seconds(attempts: int) -> int:
    """After the 1st failure wait 1 minute, then 2, 4, 8 ... at most 6 hours."""
    return min(60 * 2 ** max(attempts - 1, 0), 6 * 3600)


def http_client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(TIMEOUT_SECONDS), follow_redirects=False)


# ---- creating messages

def invoice_payload(invoice: Invoice, delivery_uuid: uuid_lib.UUID, event: str) -> dict:
    return {
        "id": str(delivery_uuid),
        "event": event,
        "created_at": timezone.now().isoformat(),
        "data": {
            "invoice": {
                "id": str(invoice.uuid),
                "number": invoice.number,
                "status": invoice.status,
                "counter": invoice.icv,
                "hash": invoice.invoice_hash,
                "attempts": invoice.attempts,
                "last_http_status": invoice.last_http_status,
                "errors": invoice.last_response.get("errors", []),
                "warnings": invoice.last_response.get("warnings", []),
                "reported_at": invoice.reported_at.isoformat() if invoice.reported_at else None,
            }
        },
    }


def enqueue_delivery(delivery_id: int) -> None:
    """If the queue is down the delivery stays pending and the sweep finds it."""
    try:
        from webhooks.tasks import deliver_webhook_task

        deliver_webhook_task.delay(delivery_id)
    except Exception:  # noqa: BLE001 - a queue failure must never undo what was already saved
        logger.exception("Could not queue webhook delivery %s; the sweep will pick it up", delivery_id)


def queue_invoice_event(invoice: Invoice) -> int:
    """Call inside the transaction that saved the invoice's new status. Returns how many messages were created."""
    if invoice.status not in TERMINAL:
        return 0
    event = f"invoice.{invoice.status}"
    created = 0
    for endpoint in WebhookEndpoint.objects.filter(unit_id=invoice.unit_id, active=True):
        delivery_uuid = uuid_lib.uuid4()
        delivery, was_created = WebhookDelivery.objects.get_or_create(
            endpoint=endpoint,
            invoice=invoice,
            event=event,
            defaults={"uuid": delivery_uuid, "payload": invoice_payload(invoice, delivery_uuid, event), "next_attempt_at": timezone.now()},
        )
        if was_created:
            created += 1
            transaction.on_commit(partial(enqueue_delivery, delivery.pk))
    return created


def queue_ping(endpoint: WebhookEndpoint) -> WebhookDelivery:
    """A test message, so a merchant can check their receiver without issuing an invoice."""
    delivery_uuid = uuid_lib.uuid4()
    payload = {"id": str(delivery_uuid), "event": "ping", "created_at": timezone.now().isoformat(), "data": {}}
    with transaction.atomic():
        delivery = WebhookDelivery.objects.create(endpoint=endpoint, event="ping", uuid=delivery_uuid, payload=payload, next_attempt_at=timezone.now())
        transaction.on_commit(partial(enqueue_delivery, delivery.pk))
    return delivery


# ---- sending

def _finish(delivery: WebhookDelivery, **fields) -> WebhookDelivery:
    WebhookDelivery.objects.filter(pk=delivery.pk).update(**fields)
    delivery.refresh_from_db()
    return delivery


def deliver(delivery_id: int, client: Optional[httpx.Client] = None) -> Optional[WebhookDelivery]:
    """Make one attempt. Returns None when the delivery is not due or another worker has it."""
    now = timezone.now()
    # Take the delivery for a while. Only one worker can win this update, so a message is not sent twice at once.
    taken = WebhookDelivery.objects.filter(pk=delivery_id, status=WebhookDelivery.Status.PENDING, next_attempt_at__lte=now).update(
        next_attempt_at=now + timedelta(seconds=LEASE_SECONDS)
    )
    if not taken:
        return None
    delivery = WebhookDelivery.objects.select_related("endpoint").get(pk=delivery_id)
    endpoint = delivery.endpoint

    def give_up(reason: str) -> WebhookDelivery:
        logger.warning("webhook delivery %s failed: %s", delivery.uuid, reason)
        return _finish(delivery, status=WebhookDelivery.Status.FAILED, last_error=reason[:300])

    if not endpoint.active:
        return give_up("The endpoint was deleted.")
    try:
        check_url(endpoint.url)
    except UnsafeUrl as error:
        return give_up(f"Not sent: {error}")

    body = json.dumps(delivery.payload, separators=(",", ":"), sort_keys=True).encode()
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "einvoice-gateway-webhooks/1",
        "X-Gateway-Event": delivery.event,
        "X-Gateway-Delivery": str(delivery.uuid),
        "X-Gateway-Signature": sign(endpoint.get_secret(), body, int(time.time())),
    }
    owns_client = client is None
    client = client or http_client()
    try:
        response = client.post(endpoint.url, content=body, headers=headers)
        http_status, error = response.status_code, ""
    except httpx.HTTPError as exc:
        http_status, error = None, f"{type(exc).__name__}: {exc}"[:300]
    finally:
        if owns_client:
            client.close()

    attempts = delivery.attempts + 1
    if http_status is not None and 200 <= http_status < 300:
        return _finish(delivery, status=WebhookDelivery.Status.DELIVERED, attempts=attempts, last_http_status=http_status, last_error="", delivered_at=timezone.now())
    if http_status == 410:
        _finish(delivery, attempts=attempts, last_http_status=http_status)
        return give_up("The endpoint answered 410 Gone.")
    reason = error or f"The endpoint answered HTTP {http_status}."
    if attempts >= MAX_ATTEMPTS:
        _finish(delivery, attempts=attempts, last_http_status=http_status)
        return give_up(f"Gave up after {attempts} attempts. Last: {reason}")
    return _finish(
        delivery,
        attempts=attempts,
        last_http_status=http_status,
        last_error=reason[:300],
        next_attempt_at=timezone.now() + timedelta(seconds=backoff_seconds(attempts)),
    )


def sweep_due_deliveries(limit: int = 500) -> int:
    """Queue every delivery whose time has come: the next attempt of a failed one, or one the queue lost."""
    from webhooks.tasks import deliver_webhook_task

    ids = list(
        WebhookDelivery.objects.filter(status=WebhookDelivery.Status.PENDING, next_attempt_at__lte=timezone.now())
        .order_by("next_attempt_at")
        .values_list("pk", flat=True)[:limit]
    )
    for delivery_id in ids:
        deliver_webhook_task.delay(delivery_id)
    return len(ids)
