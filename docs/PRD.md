# einvoice-gateway: Project Requirements Document

| | |
| --- | --- |
| Owner | Ibrahim Hussain |
| Date | 2026-12-18 |
| Status | In progress. Core API, chain, retries and webhooks are built and tested against the sandbox. See [section 17](#17-implementation-status-and-changes-from-the-plan) |
| Budget | $0 |
| Duration | 14 weeks, part-time |

## Contents

1. [Abstract](#1-abstract)
2. [Problem statement](#2-problem-statement)
3. [Goals and constraints](#3-goals-and-constraints)
4. [Users and scope](#4-users-and-scope)
5. [Requirements](#5-requirements)
6. [Architecture and diagrams](#6-architecture-and-diagrams)
7. [ZATCA technical design](#7-zatca-technical-design)
8. [API](#8-api)
9. [Technology and repository layout](#9-technology-and-repository-layout)
10. [Security](#10-security)
11. [Testing and acceptance](#11-testing-and-acceptance)
12. [DevOps and deployment](#12-devops-and-deployment)
13. [Milestones](#13-milestones)
14. [Deliverables](#14-deliverables)
15. [Risks and open questions](#15-risks-and-open-questions)
16. [Sources](#16-sources)
17. [Implementation status and changes from the plan](#17-implementation-status-and-changes-from-the-plan)

## 1. Abstract

einvoice-gateway is an API service that turns a plain JSON invoice into a signed ZATCA Phase 2 XML document and reports it to ZATCA. A POS, ERP or booking system calls one API and gets back the signed invoice, its QR code and its reporting status.

The engineering focus is reliability: an unbroken invoice chain under concurrent requests, no duplicate documents, and no lost invoices when ZATCA or the queue is down.

It is a portfolio project built at zero cost and tested only against the ZATCA developer sandbox. **It is not a ZATCA-approved product.**

## 2. Problem statement

Businesses with VAT-subject revenue above SAR 187,500 must integrate with ZATCA by 1 February 2027 (Wave 25). Many run software that cannot build, sign or report these documents.

Adding this directly to each system means handling XML, certificates, hash chaining, retries and a reporting deadline every time. A gateway solves these once, behind a simple API.

The project finishes after the Wave 25 deadline. It demonstrates the solution; it does not target that launch window.

## 3. Goals and constraints

**Goals**

- Show correct backend engineering: concurrency, idempotency, background jobs, tests.
- Show DevOps practice: reproducible deployment, monitoring, restore drills, safe releases.

**Constraints**

- No paid cloud, SaaS or domain.
- One part-time developer.
- Public repository from the first commit, with no secrets and no real taxpayer data.
- Every CV claim must have evidence in the repository.

## 4. Users and scope

| User | Need |
| --- | --- |
| Integrating developer (POS, ERP, SaaS) | One JSON API instead of XML and certificate handling |
| Business operator | See which invoices are reported, rejected or stuck |
| Gateway administrator | Onboard units, watch queues, recover from failures |

| Release | Included |
| --- | --- |
| **R1 (this document)** | Multi-tenancy, sandbox onboarding, simplified (B2C) invoices with credit and debit notes, reporting, retries, status API, webhooks, admin view, DevOps |
| **R2 (later)** | Standard (B2B) clearance (built early, in week 9), simulation environment (bilingual PDF invoices: built in week 10) |
| **Out of scope** | Accounting, inventory, payments, front-end app, production ZATCA use, Kubernetes, microservices |

## 5. Requirements

### 5.1 Functional

| ID | Requirement |
| --- | --- |
| FR-01 | Create tenants and issue API keys, stored only as hashes |
| FR-02 | Onboard an invoicing unit: CSR, compliance CSID, compliance checks, production CSID (sandbox) |
| FR-03 | Accept an invoice as JSON with an `Idempotency-Key` header |
| FR-04 | Validate input fully before a counter value is assigned |
| FR-05 | Build UBL XML with counter and previous hash, then hash, sign and add the QR code |
| FR-06 | Report simplified invoices in the background |
| FR-07 | Retry transient failures by resending the same signed document |
| FR-08 | Keep rejected documents. A correction is a new document linked to the original |
| FR-09 | Return status, signed XML, QR code and ZATCA messages |
| FR-10 | Send signed webhooks to the client on status changes |
| FR-11 | Support credit and debit notes |
| FR-12 | Provide an admin view of failed and pending invoices with manual retry |
| FR-13 | Record an audit log of every state change |

### 5.2 Non-functional

These are targets to be measured, not current results.

| Area | Target |
| --- | --- |
| Chain integrity | 100 concurrent requests on one unit give no gap or duplicate counter |
| Latency | Signed invoice returned in under 1 s (p95, local) |
| Availability of intake | Invoices are accepted and signed while ZATCA is unreachable |
| Reporting deadline | Warning at 6 hours unreported, critical alert at 20 hours (ZATCA limit is 24) |
| Recovery | Data loss window of 5 minutes or less, restore within 1 hour |
| Isolation | A tenant can never read or change another tenant's data |
| Test coverage | 85% or higher |

## 6. Architecture and diagrams

A modular Django monolith. PostgreSQL is the source of truth, including the list of invoices still waiting to be reported, so losing Redis loses no work.

### 6.1 System architecture

```mermaid
flowchart TD
    C[POS, ERP or booking system] -->|invoice JSON| P[Caddy HTTPS]
    P --> A[Django API<br/>validate, chain, sign]
    A -->|save| DB[(PostgreSQL<br/>invoices and chain heads)]
    A -->|queue job| R[(Redis)]
    R --> W[Celery worker and beat<br/>report, retry, sweep]
    W <--> DB
    W -->|report| Z[ZATCA sandbox]
    W -->|signed webhooks| C
```

### 6.2 Submit and report sequence

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant D as PostgreSQL
    participant W as Worker
    participant Z as ZATCA
    C->>A: POST /v1/invoices (Idempotency-Key)
    A->>A: Authenticate and validate
    A->>D: BEGIN, lock chain head
    D-->>A: last counter and hash
    A->>A: Build XML, hash, sign, QR
    A->>D: Save invoice, update chain head, COMMIT
    A-->>C: 201 signed invoice, status pending
    A->>W: Queue report job
    W->>Z: Report signed XML
    alt accepted
        Z-->>W: 200 or 202
        W->>D: Mark reported
    else rejected
        Z-->>W: 400 with errors
        W->>D: Mark rejected, keep in chain
    else timeout or server error
        W->>D: Keep pending, schedule retry
    end
    W-->>C: Signed webhook
```

### 6.3 Invoice lifecycle

```mermaid
stateDiagram-v2
    [*] --> Pending: signed and committed
    Pending --> Submitting: worker picks up
    Submitting --> Pending: timeout, 429, 5xx
    Submitting --> Reported: 200
    Submitting --> ReportedWithWarnings: 202
    Submitting --> Rejected: 400
    Submitting --> Blocked: 401 or 403
    Submitting --> Review: 409 or other unexpected answer
    Blocked --> Pending: fixed, manual retry
    Reported --> [*]
    ReportedWithWarnings --> [*]
    Rejected --> [*]
```

A correction to a rejected invoice is a new invoice linked to it. The rejected one never changes.

### 6.4 Data model

```mermaid
erDiagram
    TENANT ||--o{ API_KEY : has
    TENANT ||--o{ INVOICING_UNIT : owns
    INVOICING_UNIT ||--|| CHAIN_HEAD : has
    INVOICING_UNIT ||--o{ INVOICE : issues
    INVOICE ||--o{ SUBMISSION_ATTEMPT : records
    INVOICE |o--o{ INVOICE : corrects
    TENANT ||--o{ WEBHOOK_ENDPOINT : registers
    TENANT ||--o{ AUDIT_EVENT : logs

    INVOICING_UNIT {
        uuid id
        string environment
        bytes private_key_encrypted
        bytes csid_secret_encrypted
    }
    CHAIN_HEAD {
        bigint last_counter
        string last_hash
    }
    INVOICE {
        uuid id
        string number
        string type
        bigint counter
        string previous_hash
        string invoice_hash
        text signed_xml
        string status
        string idempotency_key
        string request_fingerprint
    }
    SUBMISSION_ATTEMPT {
        int http_status
        json zatca_messages
        datetime attempted_at
    }
```

Unique constraints: `(invoicing_unit, counter)` and `(tenant, idempotency_key)`.

### 6.5 Deployment

```mermaid
flowchart LR
    G[GitHub Actions] -->|SHA-tagged image| H[GHCR]
    H --> V
    subgraph V[Ubuntu VM built by Ansible]
        CA[Caddy] --> APP[Django]
        APP --> PG[(PostgreSQL)]
        WK[Celery] --> PG
        APP --> RD[(Redis)]
        WK --> RD
        PR[Prometheus] --> APP
        PR --> AM[Alertmanager]
        GF[Grafana] --> PR
    end
    PG -->|dump and WAL| BK[Backup volume]
    BK --> RT[Restore test]
```

## 7. ZATCA technical design

### 7.1 Signing order

1. Build the UBL XML with the invoice counter value (ICV) and previous invoice hash (PIH).
2. Compute the SHA-256 invoice hash.
3. Sign it with ECDSA.
4. Build the QR code. On simplified invoices it holds nine TLV tags, including the hash and signature.
5. Report to ZATCA.

### 7.2 Chain rules

ZATCA's technical guideline says a rejected document keeps its hash and counter. The next document chains from it, and a counter value is never reused. The sandbox does not enforce this (see [spike findings](spike-findings.md)), so the gateway enforces it itself and tests it against a strict fake.

### 7.3 Reliability rules

1. Lock the unit's chain head (`SELECT ... FOR UPDATE`) while assigning the counter and signing.
2. Commit the signed invoice and the new chain head in one transaction.
3. The same idempotency key and body returns the original invoice. The same key with a different body is refused.
4. A retry resends the identical signed XML, UUID and counter.
5. A scheduled sweep picks up any invoice still pending, including ones stuck in Submitting.
6. After a database restore, signing stays frozen until each chain head is checked. An older backup would otherwise reuse counters.

### 7.4 Response handling

| Result | New state | Action |
| --- | --- | --- |
| 200 | Reported | Notify client |
| 202 | Reported with warnings | Store warnings, notify client |
| 400 | Rejected | No retry. Store errors |
| 401 or 403 | Blocked | Pause the unit and alert |
| 409 or any other unexpected 4xx | Review | Stop retrying and flag for a person. The sandbox answered a repeated invoice with 200, so what production says is unverified |
| Timeout, 429 or 5xx | Pending | Retry with exponential backoff and jitter |

### 7.5 Library decision

Use `zatca-tools-sdk` (MIT) behind an internal signer interface, and check its XML with ZATCA's official SDK. The gateway's database, not the library, owns the counter and chain. The spike proved the library accepts externally supplied chain state (explicit `icv` and `pih` per invoice).

## 8. API

Clients authenticate with an API key. OpenAPI documentation is generated.

| Method and path | Purpose |
| --- | --- |
| `POST /v1/units` | Register an invoicing unit |
| `POST /v1/units/{id}/onboard` | Run sandbox onboarding |
| `POST /v1/invoices` | Create, sign and queue an invoice or note |
| `GET /v1/invoices` | List with filters and pagination |
| `GET /v1/invoices/{id}` | Status and ZATCA messages |
| `GET /v1/invoices/{id}/xml` | Signed XML |
| `POST /v1/invoices/{id}/retry` | Manual retry of a pending or blocked invoice |
| `POST /v1/webhooks` | Register a webhook endpoint |
| `GET /healthz`, `GET /readyz` | Liveness and readiness |

Illustrative request. Field names are a draft; the spike will add every field ZATCA requires.

```json
{
  "unit_id": "6f1c...",
  "number": "INV-1001",
  "type": "simplified",
  "issued_at": "2027-01-10T14:30:00+03:00",
  "currency": "SAR",
  "lines": [
    { "name": "Service fee", "quantity": "1", "unit_price": "100.00", "vat_rate": "15" }
  ]
}
```

Illustrative response:

```json
{
  "id": "b2a9...",
  "status": "pending",
  "counter": 42,
  "totals": { "net": "100.00", "vat": "15.00", "gross": "115.00" },
  "qr": "<base64 TLV>"
}
```

Error shape: `{"code": "validation_error", "message": "...", "fields": {}}`

## 9. Technology and repository layout

| Layer | Choice |
| --- | --- |
| Application | Python 3.12, Django 5.2 LTS, Django REST Framework |
| Data and jobs | PostgreSQL, Redis, Celery, Celery beat |
| Testing | pytest, factory_boy, k6 |
| Delivery | Docker Compose, Caddy, GitHub Actions, GHCR |
| Infrastructure | Ansible, Terraform (validated, applying is optional) |
| Observability | Prometheus, Grafana, Alertmanager, Loki |

```text
/app
  /tenants  /units  /invoices  /reporting  /webhooks  /audit
  /zatca            signer interface, library adapter, fake adapter
/tests              unit, concurrency, isolation, outage, sandbox
/deploy             compose, ansible, terraform
/monitoring         alert rules, dashboards
/docs               architecture, decisions, runbooks, postmortems
/.github/workflows  ci, deploy, restore test
Makefile
```

## 10. Security

- Private keys and CSID secrets are encrypted at rest with a key held outside the database.
- Only ZATCA's test VAT number and invented data are used.
- Every query is scoped to the tenant.
- Webhooks are signed and timestamped; client URLs are checked against private network addresses.
- Rate limits per API key, secret scanning, dependency and image scans.
- ZATCA's SDK files are not committed to the repository.

## 11. Testing and acceptance

| Test | Passes when |
| --- | --- |
| Concurrency | 100 parallel requests give counters with no gap or duplicate |
| Chain verifier | A command recomputes every hash link and finds no break |
| Idempotency | A repeated request creates one invoice |
| Rejection | A rejected invoice stays chained and its correction gets a new counter |
| Outage | With the fake ZATCA down, invoices queue and all report after recovery |
| Tenant isolation | Every endpoint refuses another tenant's data |
| Sandbox | Onboarding and reporting succeed against the developer sandbox |

Pull request CI uses a fake ZATCA adapter. Sandbox tests run manually or nightly, so an external outage cannot fail a build.

## 12. DevOps and deployment

- **CI:** lint, tests with PostgreSQL, coverage, image scan, push a SHA-tagged image.
- **Host:** one Ansible playbook builds an Ubuntu VM with SSH keys, firewall, Docker and Caddy.
- **Release:** start the new version, check health, switch traffic, keep the old one for rollback. Migrations follow expand then contract.
- **Backup:** nightly dump plus continuous WAL archiving, with a restore test in CI and a timed drill.
- **Monitoring:** dashboards for API, queue age and ZATCA responses; alerts for old pending invoices, rejections and failed backups.
- **Incidents:** two deliberate failures with written postmortems.

## 13. Milestones

| Weeks | Work | Done when |
| --- | --- | --- |
| 1 to 2 | Sandbox spike (**go or no-go**) | One simplified invoice is reported to the sandbox |
| 3 to 5 | Core API, chain, tenancy, CI | Concurrency and isolation tests pass |
| 6 to 7 | Retries, sweep, webhooks, admin view | Outage test passes |
| 8 to 9 | Ansible host and deployment | The host rebuilds from nothing |
| 10 | Backup and restore | Timed drill is logged |
| 11 to 12 | Monitoring and incidents | Alerts fire and two postmortems exist |
| 13 | Safe release and load test | A release under load loses no request |
| 14 | Documentation, demo, case study | All claimed evidence is linked in the README |

### Weeks 1 and 2 in detail

| When | Task |
| --- | --- |
| Days 1 to 3 | Report one sample invoice to the sandbox using the library |
| Rest of week 1 | Read the XML, hash and QR output until you can explain them |
| Week 2 | Run the same flow from Django and Celery with chain state in PostgreSQL; test a rejection and a duplicate |

If it fails, find whether XML, onboarding or the API is the blocker. If still blocked at the end of week 2, return to the booking and invoicing plan.

## 14. Deliverables

- [x] Public repository with README, architecture notes and decision records
- [x] Working API with OpenAPI documentation
- [ ] Sandbox reporting evidence (request, response, signed XML)
- [ ] CI badge, coverage figure and image scan
- [x] Concurrency, idempotency, chain and isolation test results (186 tests, run in CI)
- [ ] Ansible rebuild log and Terraform validation
- [ ] Restore drill log with measured data loss window and restore time
- [ ] Dashboards, alert screenshots and two postmortems
- [ ] Zero-downtime release log under load
- [ ] Short demo video and written case study

## 15. Risks and open questions

| Risk | Response |
| --- | --- |
| XML signing or onboarding blocks progress | Two-week gate, library first |
| The library is young or does not fit | Signer interface allows replacement |
| 14 part-time weeks is too little | Cut in order: Terraform, zero-downtime release, webhooks |
| ZATCA changes rules or sandbox | Keep ZATCA code in one adapter |
| Overclaiming on the CV | Claim only items ticked above, and say sandbox-tested |

Open questions:

- [x] Can the library take the counter and previous hash from our database? Yes, per invoice (spike, days 1 to 3)
- [x] How does the sandbox answer a resubmitted invoice? `REPORTED`, HTTP 200. Production is unverified
- [ ] Does production require invoices to arrive in counter order? The sandbox does not check, so a retry of invoice N could be overtaken by invoice N+1
- [ ] Which checks does production run on the chain and signature that the sandbox skips?
- [ ] Where will a public demo run at no cost, if at all?

## 16. Sources

- [ZATCA detailed technical guideline](https://zatca.gov.sa/en/E-Invoicing/Introduction/Guidelines/Documents/E-invoicing-Detailed-Technical-Guideline.pdf)
- [ZATCA developer portal manual](https://zatca.gov.sa/en/E-Invoicing/Introduction/Guidelines/Documents/DEVELOPER-PORTAL-MANUAL.pdf)
- [ZATCA e-invoicing explainer with Wave 25 dates](https://tempaxis.com/zatca-e-invoicing-explained/)
- [ZATCA QR code tags](https://goroute.ai/blog/zatca-qr-code-phase-2/)
- [zatca-tools-sdk](https://github.com/muhannadhg/zatca-tools-sdk)

## 17. Implementation status and changes from the plan

Last updated 2026-12-21. Sections 1 to 16 are the plan as written on 2026-12-18 and are kept unchanged below this line, so the plan and what happened can be compared. Where the two differ, this section is the truth.

### Built

| Plan | State |
| --- | --- |
| Sandbox spike (weeks 1 to 2) | Done. Go decision. See [spike findings](spike-findings.md) |
| Core API, chain, CI (weeks 3 to 5) | Done: invoices, gapless chain under concurrency, idempotency, per-key unit isolation, OpenAPI, GitHub Actions on PostgreSQL |
| Retries, sweep, webhooks (weeks 6 to 7) | Done: Celery retries with backoff, a sweep every 5 minutes, signed webhooks with an outbox, retries and delivery history |
| Docker image and compose stack | Done, verified on a laptop and in CI |
| Rate limits per API key | Done: 600 reads and 60 writes per minute by default, counted in Redis, `429` with `Retry-After` ([decision 7](decisions/0007-rate-limits-per-api-key.md)) |
| Standard (B2B) invoices, credit and debit notes (week 9) | Done: clearance with the stamped copy kept and served, notes with original and reason, the gateway checks the reference and the credit cap because the sandbox does not ([decision 9](decisions/0009-credit-and-debit-notes.md)). Checked once against the sandbox ([spike findings](spike-findings.md#week-9-standard-invoices-and-credit-and-debit-notes)). Not done in week 9: PDF output |
| Monitoring (weeks 11 to 12, partly) | Done: token-protected `/metrics`, Prometheus with 9 alert rules (unit-tested with `promtool`), a Grafana dashboard ([monitoring](monitoring.md)). Not done: alert delivery, incidents and postmortems |
| PDF output (week 10) | Done: `GET /v1/invoices/{id}/pdf`, PDF/A-3 with the XML inside, own rate limit ([decision 10](decisions/0010-pdf-output.md)). Structure inspected, **not** validated with veraPDF |
| Documentation (week 14) | Done early: README, architecture, ten decision records, demo script |

### Changed from the plan

| Plan | What was built | Why |
| --- | --- | --- |
| Tenants, with units inside them | Units only ([decision 5](decisions/0005-units-instead-of-tenants.md)) | Isolation per unit was the part that mattered. A tenant layer adds nothing a portfolio can demonstrate that units do not |
| `POST /v1/units` and a units API | Management commands: `onboard_sandbox_unit`, `create_api_key`, `list_api_keys`, `revoke_api_key` | Onboarding creates private keys, so a command run by the operator was simpler and safer than a public endpoint |
| An audit app | Not built. Each invoice and webhook delivery keeps its own attempt history | Not needed for the core behaviour, so it was cut first |
| pytest | Django's test runner (`manage.py test`) | One fewer dependency. Tests are plain `unittest` classes |
| The plan's error format | `{"error": {"code", "message", "details"}}` everywhere | Decided during week 3 |
| Caddy as the front proxy | Not built. The compose stack publishes gunicorn on `127.0.0.1:8000` | Deployment (Ansible host) has not started |
| Credit and debit notes, standard (B2B) invoices | Built in week 9 and checked against the sandbox once ([spike findings](spike-findings.md#week-9-standard-invoices-and-credit-and-debit-notes)). The gateway enforces the note rules itself ([decision 9](decisions/0009-credit-and-debit-notes.md)) | The sandbox accepted notes for invoices that do not exist. Production behaviour is unverified |
| Python 3.12 | Tested on 3.13 and 3.14, image on 3.13 | The versions installed when the work started |

### Not started

Admin view, alert delivery (Alertmanager), incidents and postmortems, Ansible, Terraform, backup and restore drill, zero-downtime release, load test, demo video, case study. The next step is a free public demo. The README states these limits openly.

### Evidence

The deliverables ticked in section 14 each link to something in the repository. Items with no tick have no evidence yet, and the CV should not claim them.

### Open questions

Both unverified production questions in section 15 are still open. The sandbox cannot answer them, and the gateway keeps its own checks so that it does not depend on the answers.
