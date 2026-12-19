from django.http import Http404
from rest_framework.exceptions import APIException
from rest_framework.views import exception_handler


def error_body(code: str, message: str, details=None) -> dict:
    return {"error": {"code": code, "message": message, "details": details or []}}


def api_exception_handler(exc, context):
    """Every error the API returns has the same shape: {"error": {"code", "message", "details"}}."""
    response = exception_handler(exc, context)
    if response is None:
        return None
    if isinstance(exc, Http404):
        code, message = "not_found", "Not found."
    elif isinstance(exc, APIException):
        code = exc.default_code
        detail = response.data.get("detail") if isinstance(response.data, dict) else None
        message = str(detail or exc.detail)
    else:
        code, message = "error", "Request failed."
    response.data = error_body(code, message)
    return response
