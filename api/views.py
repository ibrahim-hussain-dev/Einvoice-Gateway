import logging

from django.db import connection
from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError as ApiValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from api.errors import error_body
from api.serializers import ErrorSerializer, InvoiceRequestSerializer, InvoiceSerializer
from invoices.errors import DuplicateInvoiceNumber, IdempotencyConflict, InvalidInvoice, OriginalInvoiceError
from invoices.models import Invoice
from invoices.printing import NotPrintable, pdf_filename, render_invoice_pdf
from invoices.services import issue_invoice
from reporting.services import NotRetryable, requeue_invoice
from zatca.base import PdfError

logger = logging.getLogger(__name__)

IDEMPOTENCY_HEADER = OpenApiParameter(
    "Idempotency-Key", type=str, location=OpenApiParameter.HEADER, required=True,
    description="Any unique string (max 128 characters) for this invoice. Sending it again with the same body returns the same invoice and uses no new counter.",
)
ERRORS = {400: ErrorSerializer, 401: ErrorSerializer, 409: ErrorSerializer, 429: ErrorSerializer}


@extend_schema_view(
    get=extend_schema(
        summary="List invoices",
        parameters=[OpenApiParameter("status", enum=[s.value for s in Invoice.Status], description="Only invoices in this status.")],
    ),
    post=extend_schema(
        summary="Issue an invoice",
        description=(
            "Signs the invoice as the next link in the unit's chain and queues it for ZATCA. The response is immediate: poll `GET /v1/invoices/{id}` for the final status.\n\n"
            "`type` is `simplified` (B2C, reported to ZATCA) or `standard` (B2B, cleared by ZATCA; a standard invoice needs `buyer`). "
            "`kind` is `invoice`, `credit` or `debit`. A credit or debit note needs `original_invoice` and `reason`. "
            "The gateway also requires the original to be one of this unit's own invoices that ZATCA has accepted (`reported`), "
            "and credit notes together may not exceed what was invoiced. ZATCA's sandbox checks none of this."
        ),
        request=InvoiceRequestSerializer,
        parameters=[IDEMPOTENCY_HEADER],
        responses={201: InvoiceSerializer, 200: InvoiceSerializer, **ERRORS},
    ),
)
class InvoiceListCreateView(generics.ListCreateAPIView):
    serializer_class = InvoiceSerializer

    def get_queryset(self):
        queryset = Invoice.objects.filter(unit=self.request.user.unit).select_related("original").order_by("-icv")
        wanted = self.request.query_params.get("status")
        if wanted:
            if wanted not in Invoice.Status.values:
                raise ApiValidationError(f"status must be one of: {', '.join(Invoice.Status.values)}")
            queryset = queryset.filter(status=wanted)
        return queryset

    def create(self, request, *args, **kwargs):
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key:
            return Response(error_body("idempotency_key_required", "Send an Idempotency-Key header."), status=status.HTTP_400_BAD_REQUEST)
        try:
            invoice, created = issue_invoice(request.user.unit, key, request.data)
        except InvalidInvoice as error:
            return Response(error_body("invalid_invoice", str(error), error.details), status=status.HTTP_400_BAD_REQUEST)
        except IdempotencyConflict as error:
            return Response(error_body("idempotency_key_reused", str(error)), status=status.HTTP_409_CONFLICT)
        except DuplicateInvoiceNumber as error:
            return Response(error_body("duplicate_invoice_number", str(error)), status=status.HTTP_409_CONFLICT)
        except OriginalInvoiceError as error:
            return Response(error_body(error.code, str(error)), status=error.http_status)
        headers = {} if created else {"Idempotent-Replayed": "true"}
        return Response(InvoiceSerializer(invoice).data, status=201 if created else 200, headers=headers)


class UnitInvoiceMixin:
    """Looks invoices up inside the caller's own unit only, so another unit's invoice is simply not found."""

    lookup_field = "uuid"

    def get_queryset(self):
        return Invoice.objects.filter(unit=self.request.user.unit).select_related("original")


@extend_schema(summary="Get one invoice", responses={200: InvoiceSerializer, 404: ErrorSerializer, 429: ErrorSerializer})
class InvoiceDetailView(UnitInvoiceMixin, generics.RetrieveAPIView):
    serializer_class = InvoiceSerializer


class InvoiceXmlView(UnitInvoiceMixin, generics.GenericAPIView):
    serializer_class = InvoiceSerializer

    @extend_schema(
        summary="Download the invoice XML",
        description="ZATCA's stamped copy for a cleared (B2B) invoice, otherwise the XML the gateway signed.",
        responses={(200, "application/xml"): OpenApiTypes.STR, 404: ErrorSerializer, 429: ErrorSerializer},
    )
    def get(self, request, uuid):
        invoice = self.get_object()
        return HttpResponse(invoice.cleared_xml or invoice.xml, content_type="application/xml; charset=utf-8")


class InvoicePdfView(UnitInvoiceMixin, generics.GenericAPIView):
    serializer_class = InvoiceSerializer
    rate_limit_scope = "pdf"  # drawing a PDF costs far more than a read, so it has a budget of its own

    @extend_schema(
        summary="Download the printed invoice (PDF/A-3)",
        description=(
            "The invoice as a PDF/A-3 with its XML embedded, in Arabic and English, drawn from the XML ZATCA holds. "
            "A standard (B2B) invoice is printed only once ZATCA has cleared it, from ZATCA's stamped copy; before that, `409 not_printable`. "
            "A simplified (B2C) invoice is a receipt and can be printed while it still waits for ZATCA. A rejected invoice is never printed. "
            "Counted against a separate, smaller rate limit than other reads."
        ),
        responses={(200, "application/pdf"): OpenApiTypes.BINARY, 404: ErrorSerializer, 409: ErrorSerializer, 429: ErrorSerializer, 500: ErrorSerializer},
    )
    def get(self, request, uuid):
        invoice = self.get_object()
        try:
            pdf = render_invoice_pdf(invoice)
        except NotPrintable as error:
            return Response(error_body("not_printable", str(error)), status=status.HTTP_409_CONFLICT)
        except PdfError as error:
            logger.error("Could not print invoice %s: %s", invoice.pk, error)
            return Response(error_body("pdf_failed", "The invoice could not be printed."), status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'inline; filename="{pdf_filename(invoice)}"'
        response["Cache-Control"] = "private, no-store"
        return response


class InvoiceRetryView(UnitInvoiceMixin, generics.GenericAPIView):
    serializer_class = InvoiceSerializer

    @extend_schema(
        summary="Send a blocked or review invoice again",
        description="Only for invoices in `blocked` or `review`, after the cause is fixed. The signed content is not changed. A `rejected` invoice cannot be retried: issue a corrected invoice instead.",
        request=None,
        responses={202: InvoiceSerializer, 404: ErrorSerializer, 409: ErrorSerializer, 429: ErrorSerializer},
    )
    def post(self, request, uuid):
        invoice = self.get_object()
        try:
            invoice = requeue_invoice(invoice.pk)
        except NotRetryable as error:
            return Response(error_body("not_retryable", str(error)), status=status.HTTP_409_CONFLICT)
        return Response(InvoiceSerializer(invoice).data, status=status.HTTP_202_ACCEPTED)


@extend_schema(auth=[], summary="Is the service up", responses={200: OpenApiTypes.OBJECT})
class HealthView(APIView):
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        return Response({"status": "ok"})


@extend_schema(auth=[], summary="Is the service ready (database reachable)", responses={200: OpenApiTypes.OBJECT, 503: OpenApiTypes.OBJECT})
class ReadyView(APIView):
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
        except Exception:  # noqa: BLE001
            return Response({"status": "database unavailable"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response({"status": "ready"})
