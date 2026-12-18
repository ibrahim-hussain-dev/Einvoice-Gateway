"""Print the chain fields of a signed invoice: number, UUID, ICV, PIH, hash and the QR code.

Usage: python spike/read_xml.py out/INV-0001.xml
"""

from __future__ import annotations

import base64
import sys
from pathlib import Path

from lxml import etree

NS = {
    "inv": "urn:oasis:names:specification:ubl:schema:xsd:Invoice-2",
    "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
    "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
    "ds": "http://www.w3.org/2000/09/xmldsig#",
}

QR_TAGS = {
    1: "seller name",
    2: "seller VAT number",
    3: "issue timestamp",
    4: "total with VAT",
    5: "VAT amount",
    6: "invoice hash",
    7: "ECDSA signature",
    8: "public key",
    9: "certificate signature",
}


def reference(root, ref_id: str, path: str) -> str:
    found = root.xpath(f"cac:AdditionalDocumentReference[cbc:ID='{ref_id}']/{path}", namespaces=NS)
    return found[0].text.strip() if found and found[0].text else ""


def decode_qr(qr_b64: str) -> dict[int, bytes]:
    """The QR is a list of tag, length, value records. Tags 1-5 are text, 6-9 are binary."""
    data = base64.b64decode(qr_b64)
    out, pos = {}, 0
    while pos < len(data):
        tag, length = data[pos], data[pos + 1]
        out[tag] = data[pos + 2 : pos + 2 + length]
        pos += 2 + length
    return out


def main(path: str) -> None:
    root = etree.parse(path).getroot()
    text = lambda xp: (root.xpath(xp, namespaces=NS) or [None])[0]  # noqa: E731

    print(f"File            : {path}")
    print(f"Invoice number  : {text('cbc:ID').text}")
    print(f"UUID            : {text('cbc:UUID').text}")
    print(f"Issued          : {text('cbc:IssueDate').text} {text('cbc:IssueTime').text}")
    print(f"Type code       : {text('cbc:InvoiceTypeCode').text} (name={text('cbc:InvoiceTypeCode').get('name')})")
    print(f"ICV (counter)   : {reference(root, 'ICV', 'cbc:UUID')}")

    pih = reference(root, "PIH", "cac:Attachment/cbc:EmbeddedDocumentBinaryObject")
    print(f"PIH (prev hash) : {pih}")
    print(f"  as text       : {base64.b64decode(pih).decode('ascii', 'replace')}")

    # The invoice hash is the digest of the invoice body, stored in the signature block.
    digests = root.xpath("//ds:Reference/ds:DigestValue", namespaces=NS)
    print(f"Invoice hash    : {digests[0].text if digests else '(not found)'}")

    qr = reference(root, "QR", "cac:Attachment/cbc:EmbeddedDocumentBinaryObject")
    print("\nQR code (decoded)")
    for tag, value in decode_qr(qr).items():
        label = QR_TAGS.get(tag, "unknown")
        if tag <= 6:  # tag 6 is the invoice hash written as base64 text
            shown = value.decode("utf-8")
            if tag == 6 and digests:
                shown += f"  (same as invoice hash: {shown == digests[0].text})"
        else:
            shown = f"{len(value)} bytes, base64 {base64.b64encode(value).decode()[:24]}..."
        print(f"  tag {tag} {label:<22}: {shown}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
