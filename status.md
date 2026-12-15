# PDFX Core — Prototype Status & Implementation Checklist

**Source PRD:** `PDFX_Core_Complete_PRD.html` (v1.0)  
**Mode:** Single-User Local Prototype (No Auth / No Multi-Tenancy / No Cloud Ops / No Prod Hardening)  
**Last Updated:** 2026-12-15

---

## Key Points Overview

### 1. Prototype Direction
- **Hybrid Editing:** Preserve original PDF objects and unaffected content wherever practical; reflow or reconstruct affected regions when needed.
- **Browser-Based Local App:** React + TypeScript + PDF.js frontend talking to a local Python FastAPI + `pdf_engine` backend storing files on local disk (`data/`).
- **Non-Goals for Prototype:** User authentication, multi-user tenancy, S3/cloud storage, Docker/K8s deployment, compliance retention/legal holds, digital signature issuance, and unverified secure redaction.

### 2. Core Engineering Rules Kept in Prototype
- **Immutable Original:** Never overwrite the uploaded PDF; write edits/exports to separate files.
- **Canonical Geometry:** Single coordinate conversion module handling `MediaBox`, `CropBox`, `Rotate`, and browser zoom.
- **Honest Capability Labels:** Classify elements (`native_editable`, `reconstructed_editable`, `ocr_editable`, `limited`, `unsupported`) and separate extracted facts from inferred/OCR text.
- **Adapter Boundaries:** Keep `pikepdf`, `pdfplumber`, `pypdfium2`, and `fontTools` behind clean adapter interfaces in `services/pdf_engine`.
- **Independent Export Validation:** Reopen exported PDFs with `pypdfium2` + `pdfplumber` before returning download.

---

## Implementation Status Checklist

### Milestone 0 — Technical Discovery (Prototype Baseline)
- [x] Inspect workspace & runtimes (`node v24.22.3`, `npm 11.19.1`, `uv`, `python3 3.9.6`)
- [x] Define prototype scope & checklist in `status.md`
- [x] Create baseline repo structure (`docs/`, `scripts/`, `sample_documents/`)
- [x] Run PDF library spike (`scripts/spike_pdf_libs.py` with `pikepdf`, `pdfplumber`, `pypdfium2`, `fonttools`)
- [x] Document architecture, ADR, IR v1 draft, and API v1 draft

### Milestone 1 — Upload & Browser Viewer
- [ ] Initialize `services/pdf_engine` & `services/api` (FastAPI + local disk storage)
- [ ] Implement PDF upload validation (magic bytes `%PDF-`, parseability, file size/page limits)
- [ ] Implement immutable original storage + SHA-256 checksum + document list/metadata endpoints
- [ ] Implement thumbnail & original PDF streaming endpoints
- [ ] Initialize `apps/web` (React + TypeScript + Vite + PDF.js)
- [ ] Build upload UI, document list, PDF.js multi-page canvas viewer, thumbnails, page nav, and zoom/fit controls

### Milestone 2 — Parsing & Document IR
- [ ] Build canonical coordinate geometry module (backend Python + frontend TypeScript) with unit tests for rotations `0/90/180/270` & `CropBox` offsets
- [ ] Implement `ParserAdapter` (`pdfplumber` + `pikepdf` font/content-stream inspection without trusting rotated `word["size"]`)
- [ ] Extract `text_block` / `text_line` / `text_span` elements, font/color/spacing metadata, and image bounding boxes
- [ ] Classify pages (`native_text`, `scanned_image`, `mixed`, `vector_outline`) and element editability
- [ ] Expose `POST /api/v1/documents/{id}/analysis` & `GET /api/v1/documents/{id}/pages/{index}`
- [ ] Render interactive element selection bounding boxes aligned over the PDF.js canvas

### Milestone 3 — Text Editing Vertical Slice
- [ ] Implement element selection & inline text editing UI + formatting toolbar (size, color, alignment, font fallback)
- [ ] Implement font metric measurement & overflow detection (no silent font shrinking)
- [ ] Implement hybrid text engine: safe native `pikepdf` content-stream edit where feasible + clean region reconstruction fallback
- [ ] Implement preview & accept/discard flow
- [ ] Implement export pipeline + independent `pypdfium2`/`pdfplumber` validation + download

### Milestone 4 — Undo / Redo & History
- [ ] Implement versioned IR snapshots & edit operation history (`base_document_version`)
- [ ] Implement undo / redo endpoints & UI controls
- [ ] Implement rollback on failed edits/exports

### Milestone 5 — OCR for Scanned PDFs (Prototype)
- [ ] Detect image-only / scanned pages
- [ ] Integrate OCR adapter (Tesseract / available local OCR) with word/line boxes & confidence
- [ ] Build OCR review/correction UI highlighting low-confidence text & export reconstructed regions

### Milestone 6 — Local Reflow & Pagination
- [ ] Implement local paragraph reflow on text growth/shrinkage
- [ ] Detect repeated header/footer & page numbering patterns
- [ ] Generate continuation pages with carried-forward page size/template & numbering

### Milestone 7 — Tables (Prototype)
- [ ] Detect table boundaries/rows/columns with user adjustment controls
- [ ] Support cell text editing, row/column add/delete, and dimension recalculation

### Milestone 8 — Images (Prototype)
- [ ] Support image selection, move, resize (aspect-ratio preserved), insert, replace, and delete
- [ ] Preserve unaffected links/annotations/forms where practical
