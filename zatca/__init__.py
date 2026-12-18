"""Everything that talks to ZATCA lives in this package, behind one small interface (see base.py)."""


def get_adapter():
    """The adapter named in settings.ZATCA_ADAPTER."""
    from django.conf import settings
    from django.utils.module_loading import import_string

    return import_string(settings.ZATCA_ADAPTER)()
