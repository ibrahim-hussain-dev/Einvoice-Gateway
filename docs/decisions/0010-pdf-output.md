# 10. PDF/A-3 output: drawn from the XML, printed only when the invoice may be shown

## Context

A customer does not read XML. In Saudi Arabia a printed or emailed e-invoice has to carry the QR code and, for the structured copy, the XML that ZATCA holds (PDF/A-3 with the XML embedded). A client that integrates with the gateway should not need to build that itself.

The signing library (`zatca-tools-sdk`, MIT) can draw it. `zatca_tools.pdf.render` takes the XML alone and returns a bilingual PDF/A-3 with the QR code and the XML attached. Its fonts (IBM Plex Sans Arabic) are inside the package, so the Docker image needs no system fonts.

## Decision

`GET /v1/invoices/{id}/pdf` returns `application/pdf`. The gateway stores no PDF: it draws one on each request from the XML it already stores, so the printed figures cannot differ from the figures ZATCA holds.

| Invoice | When it can be printed | Drawn from |
| --- | --- | --- |
| Standard (B2B), credit or debit note | Only once ZATCA has cleared it (`reported`) and its stamped copy is stored | ZATCA's stamped copy |
| Simplified (B2C) | Any state except `rejected`, even while it waits for ZATCA | Our signed XML |
| Any, `rejected` | Never | none |

Anything else is `409 not_printable`. A standard invoice is not valid for the buyer until ZATCA has cleared it, so the gateway does not hand out a copy before that. A simplified invoice is a receipt that is given at the sale and reported afterwards, so it can be printed straight away. If the XML cannot be drawn the answer is `500 pdf_failed` with no detail in the body; the reason is logged.

The library's own "ZATCA Tools" mark in the footer is switched off, because this is the merchant's invoice. The file name is the invoice number cut down to letters, digits, `.`, `_` and `-` (the uuid if nothing is left), so a number such as `INV/2026 001` or one with a line break cannot damage the header. The response is `Cache-Control: private, no-store`.

PDFs have their own rate limit, `RATE_LIMIT_PDF_PER_MINUTE` (default 30 per key). Drawing one took about 150 to 375 ms of CPU in the spike, and 3 gunicorn workers share that budget, so the read limit of 600 a minute would have let one client keep every worker busy. The scope is counted apart from reads and writes and a view picks it with `rate_limit_scope`. 0 turns it off.

## Consequences

- Nothing new is stored, so there is nothing to migrate, back up or keep in step with the invoice.
- Each request costs CPU. The limit protects the workers; it does not make drawing cheaper. If a client needs many PDFs, the next step is to render in a Celery task and store the file, and that is not built.
- **Not validated.** The structure was inspected (PDF 1.7, XMP `pdfaid:part` 3 with conformance B, output intent, the XML attached with `AFRelationship Alternative`, fonts embedded, Arabic text shaped correctly), and the tests assert the XMP marker and that the XML in the file is the stored XML. But **no PDF/A validator (veraPDF) has been run**, so conformance is the library's claim, not something this project proved. Run veraPDF on a real output before relying on it.
- **Drawing inside the Docker image is checked only by an end-to-end run on a real stack** (see [development](../development.md#checking-a-pdf-by-hand)). The tests run outside the image.
- The PDF's metadata still names the library as its creator.
- Layout (logo, colours, a seller's address on the page) is the library's default. A custom design is not built.
