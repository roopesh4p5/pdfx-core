# PDFX Core

Browser-based **Hybrid PDF Editor** that preserves original PDF vector structures, embedded fonts, links, outlines, and untouched pages while selectively modifying, reflowing, or reconstructing only the elements a user edits.

---

## Core Design Principle: Immutable Original + Versioned IR + Diff-Based Export

Instead of converting an entire PDF into HTML/images and re-printing a flattened file, PDFX Core separates **document state** from **PDF serialization**:

1. **Immutable Original (`original.pdf`)**: Uploaded PDFs are stored untouched on disk. Every edit operates on a deep copy of a typed **Intermediate Representation (`DocumentIR`)** stored per version (`v1.json`, `v2.json`, …).
2. **Always Diff `v1` → `vN`**: Whenever a preview PDF or final export is built, `export_pdf_from_ir()` opens `original.pdf`, diffs **`original_ir` (`v1`)** against **`working_ir` (`vN`)**, and patches only the pages and PDF operators that actually changed. Undoing, rolling back, or editing the same block 10 times never compounds rasterization or font degradation.
3. **Hybrid Edit Strategies**: Unchanged pages pass straight through; small single-line text edits can patch PDF `Tj` operators in place; larger edits, reflows, tables, images, OCR regions, and shaded containers reconstruct only their local region in PDF user space.

```text
  original.pdf ──► HybridPdfParser ──► DocumentIR (v1)
                                             │
                 Edit / Paste / OCR / Undo   ▼
                                       DocumentIR (vN)
                                             │
  original.pdf + diff(v1, vN) ──► export_pdf_from_ir() ──► working/export.pdf
                                                                   │
                                            PyPdfiumValidator ◄────┘
```

---

## How the Core Engine Works (`services/pdf_engine/pdfx/`)

### 1. Canonical Geometry & Coordinate Spaces (`pdfx/geometry/transforms.py`)
PDFs store coordinates in bottom-left user space (affected by `/CropBox`, `/Rotate`, and `/UserUnit`), while browsers and layout math use top-left coordinates. Every engine module normalizes through one tested geometry layer:

- **PDF User Space** (points, bottom-left origin, unrotated) ↔ **Canonical IR Space** (points, top-left origin, rotated/cropped visual space) via `pdf_point_to_ir`, `ir_point_to_pdf`, `pdf_bbox_to_ir`, and `ir_bbox_to_pdf`.
- **Canonical IR Space** ↔ **Browser Viewport** (CSS pixels at zoom `scale`) via `ir_bbox_to_viewport` and `viewport_bbox_to_ir` (mirrored in `apps/web/src/utils/geometry.ts`).

### 2. Dual-Pass PDF Ingestion (`pdfx/adapters/hybrid_parser.py`)
`HybridPdfParser.extract_document_ir()` opens each PDF with both **`pikepdf`** (low-level object tree, `/Resources`, `/Rotate`, `/CropBox`, `/Outlines`, `/Annots`, content-stream operator ranges) and **`pdfplumber`** (character geometry, colors, rects/curves, table grids):

- **Text Blocks (`TextBlockElement`)**: Groups characters into `TextLine` and inline `TextSpan` objects (preserving per-span font size, weight, italics, and color) and records `SourceMapping.operator_range` for native content-stream mapping.
- **Tables (`pdfx/tables/extractor.py`)**: `extract_tables_from_plumber()` extracts ruled/bordered tables into `TableElement` grids (`col_widths`, `row_heights`, `TableCell` items). Text blocks whose centers fall inside a detected table are deduplicated so tables aren't double-rendered as loose text.
- **Shaded / Bordered Containers (`BoxContainer`)**: `_attach_box_containers()` inspects non-table `rects` and `curves` with non-white fill or visible stroke enclosing a single text block (such as header banners or callout cards) and attaches a `BoxContainer` (`bbox`, `original_bbox`, `fill_color`, `stroke_color`, `stroke_width`) to that `TextBlockElement`.
- **Images & Links**: Extracts native XObject metadata (`object_name`, pixel dimensions, `raw_pdf_bbox`) into `ImageElement` and `/Link` annotations into `LinkAnnotationElement`.
- **Page Classification & Repeated Bands**: Classifies each page as `native_text`, `scanned_image`, `mixed`, `vector_outline`, or `unknown`. `detect_headers_footers_and_numbering()` (`pdfx/layout/pagination.py`) identifies recurring top/bottom bands and page-number patterns (`page_x_of_y`, `page_x`, `zero_padded_*`, `numeric`, Roman numerals).

### 3. Hybrid Edit Engine (`pdfx/editing/text_editor.py`)
`apply_edit_to_ir()` is the single entry point for text, container, table, image, and page mutations. Every edit produces a new `DocumentIR` without mutating prior versions:

- **Three-Tier Text Editing (`_apply_text_block_edit`)**:
  1. **`native_in_place`**: Single-line edits without style overrides that fit within `1.15×` of the original width keep `source_type="native_pdf"` and patch the original `Tj` string directly on export.
  2. **`local_reflow`**: Multi-line edits, word wrapping (`wrap_text_to_width`), style overrides, or line-preserving inline span edits rebuild `TextLine`/`TextSpan` geometry with `source_type="reconstructed"`.
  3. **`page_pagination`** (`pdfx/layout/pagination.py`): When a `flow` body block grows or shrinks vertically, `reflow_page_blocks_and_paginate()` shifts downstream `flow` blocks and spills overflowing lines/blocks onto a continuation page created via `create_continuation_page()` (inheriting headers/footers and renumbering `Page X of Y`).
- **Reactive `BoxContainer` Behavior (`scope="box"` vs `scope="content"`)**:
  - **Content growth/shrink**: Editing text inside a container wraps against the container's inner width first, then expands `container.bbox` if lines overflow (and shrinks back toward `container.original_bbox` if shortened).
  - **Move / Resize**: `scope="box"` moves or resizes the container and its inner text together (rewrapping text when width changes). `scope="content"` moves or resizes only the text block and auto-expands the enclosing container if the content moves outside its bounds.
- **Tables (`pdfx/tables/extractor.py`)**: Supports cell editing, row/column insert/delete, move, and resize. `recalculate_table_layout()` expands row heights as cell text wraps, and `paginate_overflowing_table()` splits overflowing tables onto continuation pages while repeating the header row.
- **Images (`pdfx/images/editor.py`)**: `apply_image_operation()` handles insert, replace, move, resize (with optional aspect-ratio lock), normalized crop (`crop_norm`), and delete with low-DPI warnings. `extract_element_image_png()` materializes either uploaded assets or native PDF XObjects (with a high-DPI PDFium crop fallback) into standalone PNGs for cross-document copy/paste.
- **OCR (`pdfx/ocr/engine.py`)**: `run_ocr_on_page()` renders scanned/mixed pages via PDFium, applies contrast/EXIF preprocessing, and runs `RapidOcrAdapter` (ONNX), `TesseractOcrAdapter`, or `MacOsVisionOcrAdapter` to create `ocr_editable` blocks with confidence scores. Editing or deleting an OCR block adds its bbox to `page.ocr_masked_boxes` so only that region is masked over the original scan on export.

### 4. Diff-Based PDF Reconstruction & Validation (`export_pdf_from_ir`)
`export_pdf_from_ir()` compiles `original_ir` + `working_ir` + `original.pdf` into a valid output PDF:

1. **Page Tree & Outlines**: Copies `/Outlines` when present; appends untouched/modified pages from `original.pdf` by `source_page_index` or adds blank continuation pages for generated pages.
2. **Content-Stream Matrix Tracking**:
   - `_track_text_operator_positions()` walks `q`, `Q`, `cm`, `BT`, `Tm`, `TL`, `Td`, `TD`, `T*`, `Tj`, `TJ` to compute each text operator's exact `(pdf_x, pdf_y)` position in PDF user space.
   - `_track_shape_ops_to_remove()` tracks CTM state across non-clipping vector paths (`re`, `m`, `l`, `c`, `v`, `y`, `f`, `F`, `S`, `B`, …) to strip original shaded/bordered container shapes only when a container was deleted, moved, or resized.
3. **Selective Removal & Redraw**:
   - Unchanged pages are skipped completely.
   - Native in-place replacements swap `Tj` operand strings directly.
   - Reconstructed/deleted text blocks, modified/deleted tables, and modified/deleted image `Do` operators are stripped from the existing content stream.
   - Fresh PDF operators are appended (wrapped in `q ... Q`) for `ocr_masked_boxes`, updated `BoxContainer` fill/stroke rectangles (drawn *before* their text), per-span text (`BT ... Tf ... Tm (...) Tj ET` with WinAnsi normalization and standard Helvetica/Times/Courier font resource mapping), structured tables (`_draw_table_pdf_ops`), and embedded/repositioned image XObjects.
4. **Independent Validation (`pdfx/adapters/pypdfium_renderer.py`)**:
   - `PyPdfiumValidator` reopens every exported PDF in PDFium under a thread lock (`_PDFIUM_LOCK` — PDFium C++ internals are not thread-safe) to verify page count and extractable text. `PyPdfiumRenderer` uses the same lock to render PNG thumbnails and OCR inputs.

---

## Backend API & Persistence (`services/api/app/`)

`LocalDocumentStore` (`storage.py`) stores each document workspace under `data/documents/<doc_id>/` (override root via `PDFX_DATA_DIR`):

```text
data/
├── clipboard/                  # Cross-document clipboard JSON + extracted clip_*.png
└── documents/<doc_id>/
    ├── original.pdf            # Immutable uploaded PDF
    ├── meta.json               # Real file_name, current_version, undo/redo stacks, operations, exports
    ├── versions/v*.json        # Full DocumentIR snapshot per version
    ├── previews/v*.pdf         # Lazily generated working PDFs for PDF.js rendering
    ├── thumbnails/v*_p*.png    # Cached page thumbnails
    ├── assets/                 # Uploaded or pasted PNG/JPEG assets
    └── exports/<export_id>.pdf # Validated export artifacts
```

Key FastAPI routes (`services/api/app/main.py`):
- **Documents**: `POST /api/v1/documents`, `POST /api/v1/documents/{id}/unlock`, `GET /api/v1/documents`, `GET /api/v1/documents/{id}`, `DELETE /api/v1/documents/{id}`
- **Inspection & Rendering**: `GET /api/v1/documents/{id}/pages/{page_index}`, `GET /api/v1/documents/{id}/working-pdf`, `GET /api/v1/documents/{id}/thumbnail`
- **Edits, OCR, Undo/Redo, History**: `POST /api/v1/documents/{id}/edits` (version-checked via `base_document_version`, idempotent via `operation_id`), `POST /api/v1/documents/{id}/ocr`, `POST /api/v1/documents/{id}/undo`, `POST /api/v1/documents/{id}/redo`, `POST /api/v1/documents/{id}/rollback`
- **Cross-Document Clipboard**: `GET /api/v1/clipboard`, `POST /api/v1/clipboard/copy` (`copy_scope: "box" | "content"`), `POST /api/v1/documents/{id}/paste`
- **Export**: `POST /api/v1/documents/{id}/exports`, `GET /api/v1/documents/{id}/exports/{export_id}/download`

---

## Frontend Architecture (`apps/web/src/`)

- **Double-Buffered PDF.js Canvas + IR Overlays (`components/PdfPageCanvas.tsx`)**:
  - Renders `working-pdf` onto an offscreen canvas before blitting to the visible `<canvas>` (avoiding flicker across versions) and overlays scaled DOM boxes using `irBboxToViewportRect()`.
  - **Dual-Layer Box Selection**: Text blocks with a `BoxContainer` render an outer `.ir-container-box` (`z-index: 1`) and an inner `.ir-text-box` (`z-index: 3`). Clicking the shaded/bordered area selects **Complete Box** (`"box"`); clicking the text selects **Content Only** (`"content"`).
  - **Live Reaction**: While typing or adjusting size/weight in the Inspector, `estimatePreviewBboxes()` (`utils/geometry.ts`) updates the overlay and container dimensions live before committing; dragging in Move/Resize mode similarly translates or expands the container overlay in real time.
  - **Insert / Paste Ghost Preview**: `.overlay-layer.insert-mode` disables pointer events on existing boxes so clicks land cleanly at cursor coordinates, with `.paste-ghost-box` previewing footprint and container styling.
- **Inspector & Workspace (`components/PropertiesPanel.tsx`, `App.tsx`)**:
  - Context-sensitive Inspector for Text Blocks (with Complete Box / Content Only toggle and copy buttons), Tables (cell/row/col editing + box controls), Images (crop, aspect-ratio lock, replace), and Links, plus History drawer and keyboard shortcuts (`Cmd/Ctrl+C`, `Cmd/Ctrl+V`, `Cmd/Ctrl+Z`, `Cmd/Ctrl+Shift+Z`).

---

## Repository Structure

```text
PDFeditor/
├── README.md
├── status.md                          # Milestone checklist & progress notes
├── scripts/dev.sh                     # Starts FastAPI (:8000) + Vite (:5173)
├── services/
│   ├── pdf_engine/
│   │   ├── pyproject.toml
│   │   ├── pdfx/                      # Core engine (IR, geometry, parser, editor, tables, images, OCR, pagination)
│   │   └── tests/                     # Engine unit & integration tests
│   └── api/
│       ├── app/                       # FastAPI app, Pydantic schemas, LocalDocumentStore
│       └── tests/test_api.py          # API, copy/paste, container growth & export tests
├── apps/web/                          # React 19 + TypeScript + Vite + PDF.js frontend
├── sample_documents/                  # Synthetic test PDFs
└── docs/                              # Architecture, ADRs, IR schema, OpenAPI draft, risk register
```

---

## Quick Start & Verification

### Run Backend + Frontend Dev Servers
```bash
./scripts/dev.sh
```
This starts:
- FastAPI backend at `http://127.0.0.1:8000`
- Vite dev server at `http://localhost:5173` (proxying `/api` to the backend)

### Run Tests & Build
```bash
# Backend engine + API tests
PYTHONPATH=services/pdf_engine:services/api \
  .venv/bin/pytest services/pdf_engine/tests services/api/tests/test_api.py

# Frontend typecheck, production build & Vitest suite
npm --prefix apps/web run build
npm --prefix apps/web run test
```

---

## Further Documentation
- [Project Status & Checklist](./status.md)
- [Architecture Overview](./docs/architecture.md)
- [ADR 0001: Initial Stack & PDF Engine Strategy](./docs/architecture-decisions/0001-initial-stack-and-pdf-engine.md)
- [PDF Library & License Evaluation](./docs/library-evaluation/pdf-libraries-and-licenses.md)
- [Intermediate Representation (IR) v1.0 Draft](./docs/data-model/ir-schema-v1.md)
- [API v1 Contract Draft](./docs/api/openapi-v1-draft.md)
- [Risk Register & Open Questions](./docs/security/risk-register.md)
