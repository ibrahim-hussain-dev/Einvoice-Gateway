"""Week 9 spike: what does ZATCA's sandbox do with standard invoices and credit/debit notes?

Run from the repo root with the project's venv:

    python tools/probe_b2b_sandbox.py

It onboards a brand new sandbox unit (ZATCA's public test VAT number, throwaway keys
that exist only in this process), sends ten documents and prints one line for each:
the outcome, the HTTP status, ZATCA's error codes, and whether a cleared copy came back.

Nothing is stored, no secret is printed and no gateway database is touched.
It talks to ZATCA's sandbox only.
"""

from __future__ import annotations

import sys
import time

from zatca_tools import Zatca, ZatcaToolsError
from zatca_tools.onboarding import SAMPLE_BUYER

RUN = time.strftime("%H%M%S")  # keeps numbers unique if you run this twice
ITEMS = [{"name": "Consulting", "quantity": 2, "unit_price": 100}]


def line(label: str, result, invoice=None) -> None:
    errors = [e.code for e in result.errors]
    warnings = [w.code for w in result.warnings]
    cleared = getattr(result, "cleared_xml", None)
    stamped = ""
    if invoice is not None and cleared:
        stamped = " (differs from our signed XML)" if cleared != invoice.xml else " (same as our signed XML)"
    print(
        f"{label:52} {str(result.status):13} http={result.http_status}  "
        f"cleared_xml={'yes' if cleared else 'no'}{stamped}  errors={errors}  warnings={warnings}"
    )


def main() -> int:
    zatca = Zatca("sandbox")
    print("Onboarding a new sandbox unit (CSR, compliance checks, production CSID)...")
    try:
        zatca.onboard()
    except ZatcaToolsError as error:
        print(f"Onboarding failed: {type(error).__name__}: {error}")
        return 1
    print("Onboarded. Sending documents.\n")

    def send(label: str, payload: dict, *, resend: bool = False):
        invoice = zatca.create_invoice(payload)
        result = zatca.submit(invoice)
        line(label, result, invoice)
        if resend:
            line(label + "  [same invoice sent again]", zatca.submit(invoice), invoice)
        return invoice

    s = f"S-{RUN}"
    b = f"B-{RUN}"
    send("1  simplified invoice", {"type": "simplified", "number": s, "items": ITEMS})
    send("2  standard invoice (clearance)", {"type": "standard", "number": b, "items": ITEMS, "buyer": SAMPLE_BUYER}, resend=True)
    send("3  credit note on the standard invoice", {"type": "standard", "kind": "credit", "number": f"CN-{RUN}", "items": ITEMS, "buyer": SAMPLE_BUYER, "original_invoice": b, "reason": "Returned goods"})
    send("4  debit note on the standard invoice", {"type": "standard", "kind": "debit", "number": f"DN-{RUN}", "items": ITEMS, "buyer": SAMPLE_BUYER, "original_invoice": b, "reason": "Price adjustment"})
    send("5  simplified credit note on the simplified inv.", {"type": "simplified", "kind": "credit", "number": f"SCN-{RUN}", "items": ITEMS, "original_invoice": s, "reason": "Returned goods"})
    send("6  credit note for an invoice that does not exist", {"type": "standard", "kind": "credit", "number": f"CN2-{RUN}", "items": ITEMS, "buyer": SAMPLE_BUYER, "original_invoice": f"NO-SUCH-{RUN}", "reason": "Returned goods"})
    send("7  credit note for MORE than the original (400 vs 200)", {"type": "standard", "kind": "credit", "number": f"CN3-{RUN}", "items": [{"name": "Consulting", "quantity": 4, "unit_price": 100}], "buyer": SAMPLE_BUYER, "original_invoice": b, "reason": "Returned goods"})
    send("8  second credit note on the same invoice", {"type": "standard", "kind": "credit", "number": f"CN4-{RUN}", "items": ITEMS, "buyer": SAMPLE_BUYER, "original_invoice": b, "reason": "Returned goods again"})

    print("\nTwo local checks (nothing is sent):")
    for label, payload in (
        ("9  standard invoice without a buyer", {"type": "standard", "number": f"X1-{RUN}", "items": ITEMS}),
        ("10 credit note without original_invoice", {"type": "standard", "kind": "credit", "number": f"X2-{RUN}", "items": ITEMS, "buyer": SAMPLE_BUYER, "reason": "x"}),
    ):
        try:
            zatca.create_invoice(payload)
            print(f"{label:52} accepted locally (unexpected)")
        except ZatcaToolsError as error:
            print(f"{label:52} refused locally: {error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
