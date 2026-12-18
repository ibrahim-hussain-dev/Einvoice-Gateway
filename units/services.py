from django.db import transaction
from zatca_tools import INITIAL_PIH

from .models import ChainHead, Unit


@transaction.atomic
def create_unit(name: str, vat_number: str, credentials: dict, environment: str = "sandbox") -> Unit:
    """A unit always starts with an empty chain: counter 0 and ZATCA's fixed first previous-hash."""
    unit = Unit(name=name, vat_number=vat_number, environment=environment)
    unit.set_credentials(credentials)
    unit.save()
    ChainHead.objects.create(unit=unit, icv=0, last_hash=INITIAL_PIH)
    return unit
