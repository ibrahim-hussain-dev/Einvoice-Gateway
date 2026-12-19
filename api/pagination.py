from rest_framework.pagination import LimitOffsetPagination


class InvoicePagination(LimitOffsetPagination):
    default_limit = 50
    max_limit = 100
