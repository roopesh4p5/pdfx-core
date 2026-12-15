# ADR-0001: Initial Stack and PDF Engine Adapter Strategy

**Status:** Proposed (Pending User Licensing & Product Sign-off)  
**Date:** 2026-12-15

## Context
PDFX Core requires:
1. A responsive browser viewer/editor with accurate page-box and zoom coordinate mapping.
2. Backend PDF parsing (spans, bounding boxes, fonts, colors, page boxes, rotation, XObjects).
3. Safe hybrid PDF modification (native content-stream edits where safe + clean region/page reconstruction fallback).
4. Independent export validation (reopening with a second engine/parser to avoid blind spots).
5. Clear licensing suitable for commercial or open deployment.

## Decision

### Frontend Stack
- **React + TypeScript (strict mode)** + **Vite** for fast modular UI development.
- **PDF.js (`pdfjs-dist`, Apache-2.0)** for progressive browser rendering of PDF pages onto `<canvas>`, paired with a custom interactive SVG/HTML selection & editing overlay driven by a dedicated shared geometry module (never relying on CSS-only layout assumptions).

### Backend Stack
- **Python + FastAPI + Pydantic v2** for typed request/response schemas, OpenAPI generation, and IR validation.
- **PostgreSQL** (`postgresql@18` available locally) for document metadata, versions, edit operations, jobs, exports, and audit events.
- **Local Object Storage Adapter** for development (`data/`), behind a `StorageAdapter` interface ready for S3-compatible storage.

### PDF Engine Strategy (Adapter-Isolated Hybrid Stack)
Rather than coupling the codebase to a single PDF vendor, all PDF operations sit behind interfaces in `services/pdf_engine`:
- **Primary Permissive Stack (Recommended Default):**
  - **Parser / Inspector:** `pdfminer.six` / `pdfplumber` (MIT) + `pikepdf` (MPL-2.0, backed by `qpdf` Apache-2.0) for low-level object/content-stream inspection (`BT/ET`, `Tf`, `Tm`, `Td`, `Tj`, `TJ`, font descriptors, XObjects, AcroForms, signatures).
  - **Writer / Modifier:** `pikepdf` (MPL-2.0) for safe content-stream manipulation, resource preservation, and incremental/clean writes + `reportlab` (BSD-3-Clause) or `fpdf2` (LGPL-3.0) / `fonttools` (MIT) for region/page reconstruction and accurate font-metric measurement.
  - **Independent Renderer / Validator:** `pypdfium2` (Apache-2.0 / BSD-3-Clause, PDFium binaries) for fast server-side page rasterization (thumbnails, OCR input, visual regression comparison, and independent reopen validation).
- **Alternative High-Speed Stack (Requires AGPL Review):**
  - `PyMuPDF` (`fitz`, AGPL-3.0) provides fast C-backed text span/style extraction (`get_text("dict")`), font inspection, redaction/reconstruction, and rendering in one package—but AGPL-3.0 requires either open-sourcing the server/application under AGPL or purchasing an Artifex commercial license.

## Consequences
- **Positive:** Using `pikepdf` + `pdfplumber` + `pypdfium2` + `fonttools` keeps all core dependencies permissive or weak-copyleft (MIT / BSD / Apache-2.0 / MPL-2.0), enables **genuine two-engine cross-validation** (`pikepdf`/`pdfplumber` write & inspect vs `pypdfium2`/PDFium render & reopen), and preserves low-level PDF structure without proprietary lock-in.
- **Trade-offs:** `pikepdf` + `pdfminer` requires explicit engineering for content-stream token rewriting and font subset handling, whereas PyMuPDF bundles more out of the box at the cost of AGPL-3.0.
- **Reversibility:** Because the IR and editing orchestrator only talk to `ParserAdapter`, `WriterAdapter`, `RendererAdapter`, and `FontInspectorAdapter`, swapping or adding a `PyMuPDFAdapter` later requires zero changes to the API, IR schema, or frontend.
