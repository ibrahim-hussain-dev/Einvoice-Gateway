# Einvoice-Gateway

einvoice-gateway is an API service that turns a plain JSON invoice into a signed ZATCA Phase 2 XML document and reports it to ZATCA. A POS, ERP or booking system calls one API and gets back the signed invoice, its QR code and its reporting status.

It is a portfolio project, tested only against the ZATCA developer sandbox. It is not a ZATCA-approved product.

## Status

Week 1 sandbox spike. There is no API yet. See [docs/PRD.md](docs/PRD.md).

## Run the spike

Needs Python 3.10 or later.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python spike/day1.py
```

The script onboards to the sandbox, signs one simplified invoice, reports it, then sends the same invoice again to record how the sandbox answers a duplicate.

- `out/` holds the signed XML and ZATCA's responses.
- `.local/` holds the private key, credentials and chain state. It is ignored by git.

The sandbox issues a shared sample certificate that does not match the generated key, so an accepted invoice here does not prove the signature is valid. That needs a separate check with ZATCA's SDK.
