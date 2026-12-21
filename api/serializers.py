from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from invoices.models import Invoice


class InvoiceItemSerializer(serializers.Serializer):
    name = serializers.CharField()
    quantity = serializers.FloatField()
    unit_price = serializers.FloatField()


class InvoiceRequestSerializer(serializers.Serializer):
    """Documents the request body. The body itself is validated by the signing library, which refuses unknown fields."""

    type = serializers.ChoiceField(choices=["simplified", "standard"])
    kind = serializers.ChoiceField(choices=["invoice", "credit", "debit"], required=False)
    number = serializers.CharField(max_length=127, help_text="Your own invoice number. Unique per unit.")
    items = InvoiceItemSerializer(many=True)
    buyer = serializers.DictField(required=False, help_text="Required for standard (B2B) invoices: name, vat_number or id, address.")
    discount = serializers.FloatField(required=False)
    prices_include_vat = serializers.BooleanField(required=False)
    original_invoice = serializers.CharField(required=False, help_text="Credit and debit notes: the invoice number being adjusted.")
    reason = serializers.CharField(required=False, help_text="Credit and debit notes: why it was issued.")
    date = serializers.CharField(required=False, help_text="YYYY-MM-DD, Riyadh time. Defaults to now.")
    time = serializers.CharField(required=False, help_text="HH:MM:SS, Riyadh time. Defaults to now.")


class InvoiceSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="uuid")
    counter = serializers.IntegerField(source="icv")
    hash = serializers.CharField(source="invoice_hash")
    previous_hash = serializers.CharField(source="pih")
    original_invoice = serializers.CharField(source="original.number", read_only=True, default=None, allow_null=True, help_text="Credit and debit notes: the number of the invoice adjusted.")
    errors = serializers.SerializerMethodField()
    warnings = serializers.SerializerMethodField()

    class Meta:
        model = Invoice
        fields = [
            "id", "number", "invoice_type", "kind", "original_invoice", "reason", "total", "status", "counter", "hash", "previous_hash", "qr",
            "attempts", "last_http_status", "errors", "warnings", "created_at", "reported_at",
        ]
        read_only_fields = fields

    @extend_schema_field(serializers.ListField(child=serializers.DictField()))
    def get_errors(self, obj):
        return obj.last_response.get("errors", [])

    @extend_schema_field(serializers.ListField(child=serializers.DictField()))
    def get_warnings(self, obj):
        return obj.last_response.get("warnings", [])


class ErrorDetailSerializer(serializers.Serializer):
    code = serializers.CharField()
    message = serializers.CharField()
    details = serializers.ListField(child=serializers.DictField())


class ErrorSerializer(serializers.Serializer):
    error = ErrorDetailSerializer()


class WebhookCreateSerializer(serializers.Serializer):
    url = serializers.URLField(max_length=500, help_text="Where to send events. Must be https and public (http and localhost only in development).")


class WebhookEndpointSerializer(serializers.Serializer):
    id = serializers.UUIDField(source="uuid", read_only=True)
    url = serializers.URLField(read_only=True)
    active = serializers.BooleanField(read_only=True)
    created_at = serializers.DateTimeField(read_only=True)


class WebhookCreatedSerializer(WebhookEndpointSerializer):
    secret = serializers.CharField(read_only=True, help_text="Used to check the signature of each message. Shown only now, so store it.")


class WebhookDeliverySerializer(serializers.Serializer):
    id = serializers.UUIDField(source="uuid", read_only=True)
    event = serializers.CharField(read_only=True)
    status = serializers.CharField(read_only=True)
    attempts = serializers.IntegerField(read_only=True)
    last_http_status = serializers.IntegerField(read_only=True, allow_null=True)
    last_error = serializers.CharField(read_only=True)
    next_attempt_at = serializers.DateTimeField(read_only=True)
    created_at = serializers.DateTimeField(read_only=True)
    delivered_at = serializers.DateTimeField(read_only=True, allow_null=True)
    invoice_id = serializers.UUIDField(source="invoice.uuid", read_only=True, allow_null=True)
    payload = serializers.DictField(read_only=True)
