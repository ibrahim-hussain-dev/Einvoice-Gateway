"""An in-process stand-in for ZATCA's HTTP API, for testing the real library offline."""

import base64
import datetime
import json

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def _token() -> str:
    key = ec.generate_private_key(ec.SECP256K1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fake")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256())
    )
    return base64.b64encode(base64.b64encode(cert.public_bytes(serialization.Encoding.DER))).decode()


PASS = {"validationResults": {"status": "PASS"}, "reportingStatus": "REPORTED"}
REJECT = {
    "validationResults": {"status": "ERROR", "errorMessages": [{"type": "ERROR", "code": "BR-KSA-X", "category": "KSA", "message": "bad invoice"}]},
    "reportingStatus": "NOT_REPORTED",
}


class FakeZatcaServer:
    """Onboarding always works. Invoice reports are answered from ``replies``, then with PASS."""

    def __init__(self, replies=None):
        self.replies = list(replies or [])  # each: (status, body) or an Exception to raise
        self.reports = []  # the JSON body of every invoice report received
        self._token = _token()

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self._handle))

    def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/compliance") or path.endswith("/production/csids"):
            return httpx.Response(200, json={"binarySecurityToken": self._token, "secret": "s", "requestID": 1})
        if path.endswith("/compliance/invoices"):
            return httpx.Response(200, json=PASS)
        self.reports.append(json.loads(request.content))
        reply = self.replies.pop(0) if self.replies else (200, PASS)
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(reply[0], json=reply[1])
