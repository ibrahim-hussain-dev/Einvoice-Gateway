from dataclasses import dataclass

from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission

from units.models import ApiKey, Unit


@dataclass(frozen=True)
class ApiPrincipal:
    """Who is calling: the unit an API key belongs to. Every query in the API is scoped to it."""

    unit: Unit
    api_key: ApiKey
    is_authenticated: bool = True


class ApiKeyAuthentication(BaseAuthentication):
    """Authorization: Bearer egw_..."""

    def authenticate(self, request):
        parts = get_authorization_header(request).split()
        if not parts or parts[0].lower() != b"bearer":
            return None
        if len(parts) != 2:
            raise AuthenticationFailed("Malformed Authorization header. Use: Authorization: Bearer <api key>")
        raw = parts[1].decode("utf-8", errors="replace")
        try:
            key = ApiKey.objects.select_related("unit").get(key_hash=ApiKey.hash_key(raw), revoked_at__isnull=True)
        except ApiKey.DoesNotExist:
            raise AuthenticationFailed("Invalid or revoked API key.") from None
        return ApiPrincipal(unit=key.unit, api_key=key), key

    def authenticate_header(self, request):
        return 'Bearer realm="einvoice-gateway"'


class HasApiKey(BasePermission):
    def has_permission(self, request, view):
        return isinstance(request.user, ApiPrincipal)
