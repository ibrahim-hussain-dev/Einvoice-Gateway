# Development

Needs Python and Docker. Tested on Python 3.13 and 3.14; the Docker image uses 3.13.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

docker compose -f deploy/compose.dev.yml up -d --wait     # PostgreSQL on 5433, Redis on 6380
cp .env.example .env
echo "CREDENTIALS_ENCRYPTION_KEY=$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')" >> .env

python manage.py migrate
python manage.py test tests
```

`CREDENTIALS_ENCRYPTION_KEY` protects every stored private key and webhook secret. Back it up in a password manager. If it is lost, those secrets cannot be read. `.env` is ignored by git.

## Try it against the ZATCA sandbox

```bash
python manage.py onboard_sandbox_unit --name "Demo unit"     # CSR, compliance checks, production CSID, stored encrypted
python manage.py demo_flow --unit 1 --count 3                # three chained invoices reported to the sandbox
python manage.py create_api_key --unit 1 --name "my laptop"  # prints the key once
python manage.py runserver
```

Interactive docs are at http://127.0.0.1:8000/v1/docs.

## Commands

| Command | Purpose |
| --- | --- |
| `onboard_sandbox_unit` | Create a unit and onboard it to the sandbox |
| `demo_flow` | Issue and report a few invoices and print the chain |
| `create_api_key`, `list_api_keys`, `revoke_api_key` | Manage API keys |
| `sweep_pending` | Queue every invoice still pending or retrying |
| `sweep_webhooks` | Queue every webhook message that is due |

## Tests

186 tests. Most run on any database. Two concurrency tests need PostgreSQL (row locks) and are skipped on SQLite, and three tests (two rate-limit, one queue-length) need a real Redis (they run only when `TEST_REDIS_URL` is set, and they flush that database, so give it a throwaway one such as `redis://localhost:6380/15`). CI runs everything on PostgreSQL 16 and Redis 7.

| File | Covers |
| --- | --- |
| `test_chain.py`, `test_concurrency.py` | Counter and hash chain, idempotency, rollback, parallel writers |
| `test_reporting.py`, `test_library_adapter.py` | Outcome mapping, retries, sweep, the ZATCA library adapter |
| `test_api.py`, `test_api_keys.py` | Endpoints, authentication, unit isolation, key revocation |
| `test_webhooks.py` | Signing, URL safety, outbox, delivery, retries, leases, API |
| `test_rate_limit.py` | Per-key budgets, 429 and Retry-After, window reset, fail-open, 60 threads against Redis |
| `test_metrics.py` | Token protection, per-status gauges, label cardinality, partial failure of `/metrics` |
| `test_notes.py` | Standard invoices (clearance), credit and debit notes: original must exist, be accepted and be an invoice; credit cap; 8 parallel credit notes; real SDK XML |
| `test_credentials.py`, `test_commands.py` | Encryption at rest, management commands |

`tests/fake_zatca_server.py` is a small stand-in for ZATCA's HTTP API (reporting and clearance), so the real signing code runs offline. `zatca/fake.py` is a strict adapter that enforces the chain.

Regenerate the committed API schema after changing an endpoint:

```bash
python manage.py spectacular --file docs/openapi.yaml
```

## Checking a PDF by hand

The tests check the file's structure and that the XML inside is the stored XML. They do not prove PDF/A conformance, and they do not run inside the Docker image. To check both on a real stack, create a standard invoice with a key, wait until it is `reported`, then download it:

```bash
curl -s -H "Authorization: Bearer $KEY" http://localhost:8000/v1/invoices/<uuid>/pdf -o invoice.pdf
```

Open `invoice.pdf`. To validate it, run [veraPDF](https://verapdf.org/) with the PDF/A-3B profile on it (`verapdf --flavour 3b invoice.pdf`). Do not commit the file: it holds the invoice.

## Sandbox spike

`spike/` holds the first scripts, which call the library directly (see [spike-findings](spike-findings.md)):

```bash
python spike/day1.py
python spike/day2.py
python spike/read_xml.py out/INV-0001.xml
```

`tools/probe_b2b_sandbox.py` is the week 9 probe: it onboards a throwaway sandbox unit and sends standard invoices and credit/debit notes, printing one line per document. It prints no secret and touches no database.

Private keys and chain state from the `spike/` scripts go to `.local/`, and signed XML to `out/`. Both are ignored by git.
