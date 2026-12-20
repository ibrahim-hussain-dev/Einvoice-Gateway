from django.apps import AppConfig


class ApiConfig(AppConfig):
    name = "api"

    def ready(self):
        from api import checks, schema  # noqa: F401  registers the system check and the OpenAPI security scheme
