"""Day 2-3 spike: what does the sandbox do with a bad invoice, and what happens to the chain after?

Each probe sends one deliberately broken invoice. After every probe we send one normal
invoice chained from the probe's hash (the PRD rule: a rejected invoice keeps its counter
and hash, and the next invoice chains from it). Results go to out/probes/.

Run day1.py first: this reuses its saved sandbox credentials and chain state.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import os
import sys

from zatca_tools import ZatcaToolsError

from day1 import LOCAL, OUT, ROOT, get_client, write_private

PROBES = OUT / "probes"
HEAD = LOCAL / "chain.json"


def load_head() -> dict:
    if not HEAD.exists():
        sys.exit("No chain state found. Run `python spike/day1.py` first.")
    return json.loads(HEAD.read_text())


def sign(zatca, head: dict, name: str, **extra):
    """Sign one invoice from our chain state, then advance the chain (before sending)."""
    icv = extra.pop("icv", head["icv"] + 1)
    invoice = zatca.create_invoice(
        {
            "type": "simplified",
            "number": f"PRB-{icv:04d}-{name}"[:60],
            "icv": icv,
            "pih": extra.pop("pih", head["hash"]),
            "items": [{"name": "Consulting service", "quantity": 1, "unit_price": 100}],
        }
    )
    head["icv"] = max(head["icv"], invoice.icv)
    head["hash"] = invoice.hash
    write_private(HEAD, head)
    return invoice


def send(zatca, label: str, invoice) -> dict:
    result = zatca.submit(invoice)
    (PROBES / f"{label}.json").write_text(
        json.dumps({"summary": result.to_dict(), "raw": result.raw}, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    first = result.error
    return {
        "label": label,
        "icv": invoice.icv,
        "status": result.status,
        "http": result.http_status,
        "validation": result.validation_status,
        "first_error": f"{first.code}: {first.message}"[:90] if first else "",
    }


def tamper_amount(invoice):
    """Change the item name inside the signed XML, as if someone edited it afterwards."""
    changed = invoice.xml.replace("Consulting service", "Consulting servicE", 1)
    assert changed != invoice.xml
    return dataclasses.replace(invoice, xml=changed)


def other_hash(invoice):
    """Claim a different invoice hash than the document really has."""
    return dataclasses.replace(invoice, hash=base64.b64encode(os.urandom(32)).decode())


def main(http_client=None) -> int:
    PROBES.mkdir(parents=True, exist_ok=True)
    zatca = get_client(http_client)
    head = load_head()
    rows = []

    probes = [
        ("a-tampered-xml", lambda: tamper_amount(sign(zatca, head, "tamper"))),
        ("b-wrong-hash-claimed", lambda: other_hash(sign(zatca, head, "hash"))),
        ("c-wrong-pih", lambda: sign(zatca, head, "pih", pih=base64.b64encode(os.urandom(32)).decode())),
        ("d-repeated-icv", lambda: sign(zatca, head, "icv", icv=head["icv"])),
        ("e-icv-gap", lambda: sign(zatca, head, "gap", icv=head["icv"] + 5)),
    ]

    for label, build in probes:
        rows.append(send(zatca, label, build()))
        rows.append(send(zatca, f"{label}--next", sign(zatca, head, "next")))

    print(f"\n{'probe':<28}{'icv':>5}  {'status':<14}{'http':<6}{'validation':<11}first error")
    for r in rows:
        print(f"{r['label']:<28}{r['icv']:>5}  {r['status']:<14}{str(r['http']):<6}{str(r['validation']):<11}{r['first_error']}")
    print(f"\nFull responses: {PROBES.relative_to(ROOT)}/")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ZatcaToolsError as error:
        print(f"\nFAILED: {type(error).__name__}: {error}", file=sys.stderr)
        sys.exit(1)
