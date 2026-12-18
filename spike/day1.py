"""Day 1 spike: onboard to ZATCA's sandbox, sign one simplified invoice, report it twice.

Questions this answers:
  1. Can we keep the counter and previous hash ourselves and pass them to the library?
  2. What does the sandbox answer when the same invoice is sent again?
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from zatca_tools import Chain, Zatca, ZatcaToolsError

ROOT = Path(__file__).resolve().parent.parent
LOCAL = ROOT / ".local"  # secrets and chain state, ignored by git
OUT = ROOT / "out"  # signed XML and responses, ignored by git


def write_private(path: Path, data: dict) -> None:
    """Write JSON readable only by you, replacing the file in one step."""
    temp = path.with_suffix(".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    os.replace(temp, path)


def get_client(http_client=None) -> Zatca:
    """Reuse saved sandbox credentials, or onboard once and save them."""
    saved = LOCAL / "credentials.json"
    if saved.exists():
        print("Using saved credentials.")
        return Zatca("sandbox", credentials=json.loads(saved.read_text()), http_client=http_client)

    print("Onboarding to the sandbox (CSR, compliance checks, production CSID)...")
    zatca = Zatca("sandbox", http_client=http_client)
    credentials = zatca.onboard()
    write_private(saved, credentials.export())
    print("Onboarded.")
    return zatca


def show(label: str, result, path: Path) -> None:
    path.write_text(result.to_json(), encoding="utf-8")
    print(f"\n{label}")
    print(f"  status      : {result.status}")
    print(f"  HTTP status : {result.http_status}")
    for message in result.errors:
        print(f"  error       : {message.code}: {message.message}")
    for message in result.warnings:
        print(f"  warning     : {message.code}: {message.message}")
    print(f"  saved       : {path.relative_to(ROOT)}")


def main(http_client=None) -> int:
    LOCAL.mkdir(mode=0o700, exist_ok=True)
    OUT.mkdir(exist_ok=True)

    zatca = get_client(http_client)

    # Our own chain state. Later this becomes a locked row in PostgreSQL.
    head_file = LOCAL / "chain.json"
    head = json.loads(head_file.read_text()) if head_file.exists() else Chain.new().to_dict()
    counter = head["icv"] + 1

    invoice = zatca.create_invoice(
        {
            "type": "simplified",
            "number": f"INV-{counter:04d}",
            "icv": counter,
            "pih": head["hash"],
            "items": [{"name": "Consulting service", "quantity": 1, "unit_price": 100}],
        }
    )

    # Advance the chain as soon as the invoice is signed, before sending it:
    # a rejected invoice keeps its counter and its place in the chain.
    xml_file = invoice.save_xml(OUT / f"{invoice.number}.xml")
    write_private(head_file, {"icv": invoice.icv, "hash": invoice.hash})
    print(f"\nSigned {invoice.number} (counter {invoice.icv}) -> {xml_file.relative_to(ROOT)}")

    first = zatca.submit(invoice)
    show("First report", first, OUT / f"{invoice.number}-result.json")

    again = zatca.submit(invoice)
    show("Same invoice sent again", again, OUT / f"{invoice.number}-resubmit.json")

    return 0 if first.success else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ZatcaToolsError as error:
        print(f"\nFAILED: {type(error).__name__}: {error}", file=sys.stderr)
        report = getattr(error, "report", None)
        if report is not None:
            print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
