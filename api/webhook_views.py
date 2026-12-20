from django.conf import settings
from django.http import Http404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.response import Response

from api.errors import error_body
from api.serializers import (
    ErrorSerializer,
    WebhookCreatedSerializer,
    WebhookCreateSerializer,
    WebhookDeliverySerializer,
    WebhookEndpointSerializer,
)
from webhooks.models import WebhookDelivery, WebhookEndpoint
from webhooks.security import UnsafeUrl, check_url
from webhooks.services import queue_ping

ERRORS = {401: ErrorSerializer, 404: ErrorSerializer, 429: ErrorSerializer}


class UnitEndpointMixin:
    """Looks endpoints up inside the caller's own unit only."""

    lookup_field = "uuid"

    def unit_endpoints(self):
        if getattr(self, "swagger_fake_view", False):
            return WebhookEndpoint.objects.none()
        return WebhookEndpoint.objects.filter(unit=self.request.user.unit)

    def get_endpoint(self, uuid, active_only=True):
        queryset = self.unit_endpoints()
        if active_only:
            queryset = queryset.filter(active=True)
        try:
            return queryset.get(uuid=uuid)
        except WebhookEndpoint.DoesNotExist:
            raise Http404 from None


@extend_schema(tags=["webhooks"])
class WebhookListCreateView(UnitEndpointMixin, generics.ListCreateAPIView):
    serializer_class = WebhookEndpointSerializer

    def get_queryset(self):
        return self.unit_endpoints().filter(active=True).order_by("-id")

    @extend_schema(summary="List webhook endpoints", responses={200: WebhookEndpointSerializer(many=True), 401: ErrorSerializer, 429: ErrorSerializer})
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(
        summary="Register a webhook endpoint",
        description=(
            "The gateway sends a signed POST to this URL when an invoice reaches `reported`, `rejected`, `blocked` or `review`. "
            "The response holds the signing `secret` once. It cannot be shown again."
        ),
        request=WebhookCreateSerializer,
        responses={201: WebhookCreatedSerializer, 400: ErrorSerializer, 401: ErrorSerializer, 409: ErrorSerializer, 429: ErrorSerializer},
    )
    def post(self, request, *args, **kwargs):
        body = WebhookCreateSerializer(data=request.data)
        if not body.is_valid():
            details = [{"field": field, "message": str(errors[0])} for field, errors in body.errors.items()]
            return Response(error_body("invalid_webhook", "The request body is not valid.", details), status=status.HTTP_400_BAD_REQUEST)
        url = body.validated_data["url"]
        try:
            check_url(url)
        except UnsafeUrl as error:
            return Response(error_body("invalid_url", str(error)), status=status.HTTP_400_BAD_REQUEST)
        unit = request.user.unit
        if self.unit_endpoints().filter(active=True).count() >= settings.WEBHOOK_MAX_ENDPOINTS_PER_UNIT:
            return Response(
                error_body("webhook_limit_reached", f"A unit can have at most {settings.WEBHOOK_MAX_ENDPOINTS_PER_UNIT} webhook endpoints. Delete one first."),
                status=status.HTTP_409_CONFLICT,
            )
        endpoint, secret = WebhookEndpoint.create_for(unit, url)
        data = dict(WebhookEndpointSerializer(endpoint).data, secret=secret)
        return Response(data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["webhooks"])
class WebhookDetailView(UnitEndpointMixin, generics.GenericAPIView):
    serializer_class = WebhookEndpointSerializer

    @extend_schema(
        summary="Delete a webhook endpoint",
        description="Stops all messages to it. Messages that were still waiting are marked failed. The delivery history stays readable.",
        responses={204: None, 401: ErrorSerializer, 404: ErrorSerializer, 429: ErrorSerializer},
    )
    def delete(self, request, uuid):
        endpoint = self.get_endpoint(uuid)
        endpoint.active = False
        endpoint.disabled_at = timezone.now()
        endpoint.save(update_fields=["active", "disabled_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["webhooks"])
class WebhookPingView(UnitEndpointMixin, generics.GenericAPIView):
    serializer_class = WebhookDeliverySerializer

    @extend_schema(
        summary="Send a test message",
        description="Queues a `ping` event so you can check your receiver and its signature check without issuing an invoice.",
        request=None,
        responses={202: WebhookDeliverySerializer, **ERRORS},
    )
    def post(self, request, uuid):
        delivery = queue_ping(self.get_endpoint(uuid))
        return Response(WebhookDeliverySerializer(delivery).data, status=status.HTTP_202_ACCEPTED)


@extend_schema(
    tags=["webhooks"],
    summary="List the messages sent to an endpoint",
    parameters=[OpenApiParameter("status", enum=[s.value for s in WebhookDelivery.Status], description="Only messages in this status.")],
    responses={200: WebhookDeliverySerializer(many=True), **ERRORS},
)
class WebhookDeliveryListView(UnitEndpointMixin, generics.ListAPIView):
    serializer_class = WebhookDeliverySerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return WebhookDelivery.objects.none()
        endpoint = self.get_endpoint(self.kwargs["uuid"], active_only=False)  # history stays readable after the endpoint is deleted
        queryset = endpoint.deliveries.select_related("invoice").order_by("-id")
        wanted = self.request.query_params.get("status")
        if wanted in WebhookDelivery.Status.values:
            queryset = queryset.filter(status=wanted)
        return queryset
