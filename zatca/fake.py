"""A ZATCA stand-in for tests and for working offline.

With ``strict=True`` it also enforces the chain the way the ZATCA guideline describes
(the real sandbox does not, see docs/spike-findings.md): each invoice must carry
counter = last seen + 1 and previous hash = hash of the last seen invoice. A rejected
invoice still counts as seen, because a rejected document keeps its place in the chain.
"""

from __future__ import annotations

import base64
import hashlib
import uuid as uuid_lib
from collections import deque
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Optional, Union

from zatca_tools import INITIAL_PIH

from .base import InvalidInvoiceError, Outcome, SignedInvoice, SubmitOutcome


class FakeAdapter:
    def __init__(self, script: Optional[Iterable[Union[Outcome, SubmitOutcome]]] = None, strict: bool = False) -> None:
        self.script = deque(script or [])  # answers to give, in order. When empty, everything is REPORTED
        self.strict = strict
        self.submissions: list[SignedInvoice] = []  # every submit() call, in order
        self._head = (0, INITIAL_PIH)
        self._verdicts: dict[str, SubmitOutcome] = {}

    def onboard(self) -> dict[str, str]:
        return {"certificate": "fake", "secret": "fake", "private_key": "fake"}

    def sign(self, credentials: Mapping[str, str], payload: Mapping[str, Any], icv: int, pih: str) -> SignedInvoice:
        items = payload.get("items")
        if not isinstance(items, list) or not items:
            raise InvalidInvoiceError("An invoice needs items.", [{"field": "items", "message": "items is required."}])
        digest = hashlib.sha256(f"{payload['number']}|{icv}|{pih}".encode()).digest()
        now = datetime.now(timezone.utc)
        return SignedInvoice(
            invoice_type=payload.get("type", "simplified"),
            kind=payload.get("kind", "invoice"),
            number=str(payload["number"]),
            uuid=str(uuid_lib.uuid4()),
            icv=icv,
            pih=pih,
            hash=base64.b64encode(digest).decode(),
            qr="fake-qr",
            xml=f"<Invoice><ID>{payload['number']}</ID><ICV>{icv}</ICV><PIH>{pih}</PIH></Invoice>",
            date=now.strftime("%Y-%m-%d"),
            time=now.strftime("%H:%M:%S"),
        )

    def submit(self, credentials: Mapping[str, str], invoice: SignedInvoice) -> SubmitOutcome:
        self.submissions.append(invoice)

        scripted = self.script.popleft() if self.script else None
        if isinstance(scripted, Outcome):
            scripted = SubmitOutcome(scripted, http_status={Outcome.REPORTED: 200, Outcome.REJECTED: 400, Outcome.BLOCKED: 401}.get(scripted))
        if scripted is not None and scripted.kind in (Outcome.RETRY, Outcome.BLOCKED, Outcome.REVIEW):
            return scripted  # no verdict on the invoice, so the chain does not move

        if invoice.uuid in self._verdicts:  # the same invoice again: same answer, chain untouched
            return self._verdicts[invoice.uuid]

        verdict = scripted
        if self.strict:
            icv, last_hash = self._head
            if invoice.icv != icv + 1 or invoice.pih != last_hash:
                verdict = SubmitOutcome(
                    Outcome.REJECTED,
                    http_status=400,
                    errors=({"code": "FAKE_CHAIN_VIOLATION", "message": f"expected counter {icv + 1} and the previous hash of counter {icv}"},),
                )
        if verdict is None:
            verdict = SubmitOutcome(Outcome.REPORTED, http_status=200)

        self._verdicts[invoice.uuid] = verdict
        self._head = (invoice.icv, invoice.hash)  # reported or rejected, the invoice has been seen
        return verdict
