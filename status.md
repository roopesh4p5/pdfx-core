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
- [x] Initialize `services/pdf_engine` & `services/api` (FastAPI + local disk storage in `data/`)
- [x] Implement PDF upload validation (magic bytes `%PDF-`, parseability, 50 MB / 200-page prototype limits)
- [x] Implement immutable original storage + SHA-256 checksum + document list/metadata endpoints
- [x] Implement thumbnail (`pypdfium2`) & original/working PDF streaming endpoints
- [x] Initialize `apps/web` (React + TypeScript + Vite + PDF.js)
- [x] Build upload UI, document list, PDF.js multi-page canvas viewer, thumbnails, page nav, and zoom controls

### Milestone 2 — Parsing & Document IR
- [x] Build canonical coordinate geometry module (backend Python + frontend TypeScript) with unit tests for rotations `0/90/180/270` & `CropBox` offsets
- [x] Implement `HybridPdfParser` (`pdfplumber` + `pikepdf` font/content-stream inspection with rotation-invariant font size)
- [x] Extract `text_block` / `text_line` / `text_span` elements, font/color/spacing metadata, and image bounding boxes
- [x] Classify pages (`native_text`, `scanned_image`, `mixed`, `vector_outline`) and element editability
- [x] Expose `POST /api/v1/documents/{id}/analysis` & `GET /api/v1/documents/{id}/pages/{index}`
- [x] Render interactive element selection bounding boxes aligned over the PDF.js canvas

### Milestone 3 — Text Editing Vertical Slice
- [x] Implement element selection & inline text editing UI + formatting controls (size, bold, italic, color)
- [x] Implement glyph width measurement & overflow detection (no silent font shrinking)
- [x] Implement hybrid text engine: safe native `pikepdf` content-stream edit where feasible + clean region reconstruction fallback
- [x] Implement working preview PDF streaming (`GET /api/v1/documents/{id}/working-pdf`)
- [x] Implement export pipeline + independent `pypdfium2` + `pdfplumber` validation + download

### Milestone 4 — Undo / Redo & History
- [x] Implement versioned IR snapshots & edit operation history (`base_document_version` optimistic concurrency + idempotent `operation_id`)
- [x] Implement undo / redo endpoints & UI controls (plus `Cmd/Ctrl+Z`, `Cmd/Ctrl+Shift+Z`, `Escape`)
- [x] Implement persistent rollback UI / version browser (`GET /edits`, `POST /rollback`, History drawer)

### Milestone 5 — OCR for Scanned PDFs (Prototype)
- [x] Detect image-only / scanned pages (`page_class == "scanned_image"`)
- [x] Integrate OCR adapters (`MacOsVisionOcrAdapter`, `TesseractOcrAdapter`, `RapidOcrAdapter`) with word/line boxes & confidence
- [x] Build OCR review & correction UI highlighting low-confidence text & export region-level reconstructed text cleanly

### Milestone 6 — Local Reflow & Pagination
- [x] Implement local paragraph reflow on text growth/shrinkage (`flow` vs `fixed`/`repeated` policy)
- [x] Detect repeated header/footer & page numbering patterns (`1, 2, 3`, `01`, `Page X of Y`, Roman)
- [x] Generate continuation pages with carried-forward page size/template & updated numbering
- [x] Implement safe blank-page / content-page deletion confirmation guard (`delete_page_safely`)

### Milestone 7 — Tables (Prototype)
- [x] Detect bordered table boundaries/rows/columns with confidence scores (`TableElement`)
- [x] Support cell text editing, row/column add/delete, dimension recalculation, and multi-page header-repeating continuation

### Milestone 8 — Images & Links (Prototype)
- [x] Support image selection, move, resize (aspect-ratio preserved by default), crop, insert, replace, and delete (with PNG alpha `SMask`)
- [x] Extract & preserve unaffected links/annotations/outlines (`LinkAnnotationElement`)

### Milestone 1 Password Unlock Follow-Up
- [x] Support authorized password-protected PDFs via optional upload password or `POST /api/v1/documents/{id}/unlock` + UI unlock prompt
