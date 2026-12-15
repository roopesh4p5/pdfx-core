# PDFX Core — Prototype Architecture

**Scope:** Single-user local browser-based PDF editor prototype (no authentication, multi-tenancy, S3, or production ops).

## 1. Monorepo Layout
```text
PDFeditor/
├── apps/web/                 # React + TypeScript + Vite + PDF.js browser editor
├── services/pdf_engine/      # Adapter-isolated PDF parser, IR, geometry, writer & validator
├── services/api/             # FastAPI local REST API + local filesystem storage (data/)
├── sample_documents/         # Synthetic test PDFs
└── docs/                     # Design & API docs
```

## 2. Logical Layers
1. **Browser Editor (`apps/web`)**:
   - Uploads PDFs, renders pages progressively with `pdfjs-dist`, aligns selection/editing overlays using a dedicated TypeScript geometry module, and sends structured edit/export requests to FastAPI.
2. **Local API (`services/api`)**:
   - Validates PDFs (`%PDF-` signature + `pikepdf` parse), saves immutable originals under `data/documents/{doc_id}/original.pdf`, persists document metadata + versioned IR JSON under `data/documents/{doc_id}/`, and runs `pdf_engine` operations.
3. **PDF Engine (`services/pdf_engine`)**:
   - **Adapters:** `pikepdf` (structure + content-stream inspection/writing), `pdfplumber`/`pdfminer.six` (span & layout extraction), `pypdfium2` (thumbnails, OCR rendering, independent export validation), `fontTools` (glyph metrics).
   - **Core Domain:** Pydantic IR v1.0 models, canonical top-left `CropBox`-adjusted coordinate transforms, hybrid text editing & region reconstruction, and export verification.
