# Technical Risk Register & Open Product Decisions

## 1. Technical Risk Register

| ID | Risk | Severity | Mitigation Strategy |
| --- | --- | --- | --- |
| R-01 | Text split across multiple `Tj`/`TJ` operators or glyph fragments | High | Do not assume 1 line = 1 operator; extract operator ranges & fall back to region reconstruction when native patching is unsafe |
| R-02 | Original font is subsetted or lacks editable encoding/ToUnicode | High | Inspect `FontDescriptor`, embedded stream, and `cmap` via FontTools; require explicit substitution policy & user warning |
| R-03 | Text rendered as vector outlines (`re`/`m`/`l`/`c`) | High | Detect zero text operators + vector paths; classify as `limited`/`unsupported` for native text edit (OCR/replacement only) |
| R-04 | Page boxes (`MediaBox`/`CropBox`) & `Rotate` cause misaligned overlays | High | Single canonical top-left `CropBox`-adjusted IR coordinate space + unit tests across `0/90/180/270` rotations and non-zero origins |
| R-05 | Visual overlay covers old text instead of removing it | High | Never ship white-box masking for native text edits; remove/rewrite underlying content stream or reconstruct region, then verify via extraction |
| R-06 | Confusing visual cover with secure redaction | Critical | Keep secure redaction out of MVP; never advertise visual replacement as redaction |
| R-07 | PDF library licensing conflict (`PyMuPDF` AGPL-3.0) | High | Default to permissive/MPL stack (`pikepdf` + `pdfplumber` + `pypdfium2` + `fontTools` + `ReportLab`) behind adapters |
| R-08 | Decompression bombs / pathological PDFs exhausting memory | High | Enforce strict upload size, page count, stream expansion limits, and timeouts in isolated worker execution |
| R-09 | Modifying signed PDFs silently invalidates signatures | High | Detect `/Sig` / `/ByteRange` fields during analysis; warn user and keep immutable original intact |
| R-10 | Unvalidated exports corrupt output in third-party viewers | High | Mandatory reopen + parse + text extraction + visual diff via independent PDFium validator before download |

---

## 2. Open Product Decisions (Requires User Confirmation)
Per PRD Section 27.5, the following non-reversible product decisions will not be silently assumed for production:

1. **Deployment & Authentication:** Single-user local workspace vs. multi-user / multi-tenant SaaS with login?
2. **PDF Library Licensing:** Confirm whether we should standardize strictly on the non-AGPL stack (`pikepdf` + `pdfplumber` + `pypdfium2` + `ReportLab` + `PDF.js`) or if `PyMuPDF` (AGPL-3.0 / commercial) is acceptable.
3. **Upload & Resource Limits:** Target max file size (e.g., 50 MB) and max page count (e.g., 200 pages) for MVP.
4. **Storage & Retention:** Local disk vs. S3/MinIO for dev/prod, and retention/deletion rules for uploaded documents and prior versions.
5. **Initial OCR Languages:** English (`eng`) only for Phase 2 initial rollout, or specific additional languages?
6. **Formal / Medical Document Policy:** Specific audit-trail fields or confirmation prompts desired when attestation/signature blocks are detected?
