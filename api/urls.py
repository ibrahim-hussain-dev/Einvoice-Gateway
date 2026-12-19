from django.urls import path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from api import views

urlpatterns = [
    path("v1/invoices", views.InvoiceListCreateView.as_view(), name="invoice-list"),
    path("v1/invoices/<uuid:uuid>", views.InvoiceDetailView.as_view(), name="invoice-detail"),
    path("v1/invoices/<uuid:uuid>/xml", views.InvoiceXmlView.as_view(), name="invoice-xml"),
    path("v1/invoices/<uuid:uuid>/retry", views.InvoiceRetryView.as_view(), name="invoice-retry"),
    path("healthz", views.HealthView.as_view(), name="healthz"),
    path("readyz", views.ReadyView.as_view(), name="readyz"),
    path("v1/schema", SpectacularAPIView.as_view(authentication_classes=[], permission_classes=[]), name="schema"),
    path("v1/docs", SpectacularSwaggerView.as_view(url_name="schema", authentication_classes=[], permission_classes=[]), name="docs"),
]
