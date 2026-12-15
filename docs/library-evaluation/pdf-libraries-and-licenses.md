# PDF Library & Dependency License Evaluation

**Purpose:** Evaluate candidate PDF libraries for parsing, text/font extraction, native content-stream modification, region reconstruction, server-side rendering, and browser viewing (Milestone 0 requirement).

---

## 1. Candidate Comparison Matrix

| Library | Role | License | Key Capabilities | Key Limitations / Risks |
| --- | --- | --- | --- | --- |
| **PDF.js (`pdfjs-dist`)** | Browser PDF viewer | **Apache-2.0** | Progressive canvas rendering, page boxes/rotation metadata, battle-tested browser compatibility | Renderer only; does not write/modify PDFs; requires careful coordinate alignment with backend IR |
| **pikepdf** (`qpdf` binding) | Low-level PDF parser & writer | **MPL-2.0** (`qpdf`: Apache-2.0) | Full access to PDF objects, pages, MediaBox/CropBox, content-stream parsing (`parse_content_stream` / `unparse_content_stream`), resource preservation, signature/encryption detection | Does not compute glyph widths/layout or render pages to pixels; content-stream text replacement requires handling encodings/ToUnicode/subset fonts carefully |
| **pdfminer.six / pdfplumber** | Text, font & layout extraction | **MIT** | Char/span-level coordinates, font name, size, color, matrix, line/rect extraction, table candidate heuristics | Pure Python (slower on huge 500+ page docs); does not write/modify PDFs |
| **pypdfium2** (PDFium) | Server-side renderer & independent validator | **Apache-2.0 / BSD-3-Clause** (bundled PDFium) | Fast native rendering to PIL/PNG (thumbnails, OCR input, visual diff), independent text extraction & page-box verification | Binary wheels per OS/arch; C++ PDFium editing APIs are lower-level than `pikepdf` for Python |
| **fontTools** | Font inspection & glyph width measurement | **MIT** | Inspects embedded TrueType/OpenType/CFF streams, `cmap`, `hmtx` glyph advance widths for accurate overflow measurement | Does not parse PDF containers on its own (receives font streams from `pikepdf`) |
| **ReportLab** | Region / page PDF reconstruction | **BSD-3-Clause** | Programmatic generation of text blocks, wrapped paragraphs, tables, images, and pages to merge/overlay via `pikepdf` | Separate coordinate/font model; needs careful font embedding/licensing checks |
| **PyMuPDF (`fitz`)** | All-in-one parser, renderer, writer | **AGPL-3.0** (Commercial option) | Very fast C/MuPDF engine, rich `dict`/`rawdict` text spans, built-in rendering, font metrics, and PDF manipulation | **AGPL-3.0 copyleft** applies to network SaaS unless commercially licensed from Artifex |
| **Tesseract (`pytesseract` / CLI)** | OCR engine (Phase 2) | **Apache-2.0** | Word/line bounding boxes, confidence scores, multi-language support | Requires native `tesseract` binary + traineddata; sensitive to skew/resolution |

---

## 2. Licensing Assessment Summary

- **Permissive / Safe Default Combo:** `PDF.js` (Apache-2.0) + `pikepdf` (MPL-2.0, file-level copyleft only if modifying pikepdf itself) + `pdfminer.six`/`pdfplumber` (MIT) + `pypdfium2` (Apache-2.0/BSD) + `fontTools` (MIT) + `ReportLab` (BSD-3-Clause).
  - Compatible with both open-source and proprietary/commercial SaaS deployments without AGPL obligations.
- **Copyleft Watchlist:**
  - `PyMuPDF` (**AGPL-3.0**): Do **not** make it a hard requirement unless the user explicitly approves AGPL-3.0 or commercial licensing.
  - `fpdf2` (**LGPL-3.0**): Prefer `ReportLab` (BSD-3-Clause) over `fpdf2` unless LGPL dynamically linked terms are preferred.
  - System fonts / embedded PDF fonts: Never extract and re-embed third-party subset fonts for arbitrary new glyphs without verifying embedding flags (`fsType`) and font licensing.

---

## 3. Spike Verification Results (`scripts/spike_pdf_libs.py`)
Executed on 2026-12-15 inside `.venv` (`pikepdf 9.11.0`, `pdfplumber 0.11.8`, `pypdfium2 5.15.2`, `fonttools 4.60.2`, `reportlab 5.1.0`):

1. **Runtime constraint discovered:** `reportlab 5.1.0` requires **Python 3.10+** (failed on system Python 3.9.6). Backend services must target **Python 3.11/3.12+**.
2. **Simple native text (`01_native_simple.pdf`):** `pdfplumber` extracted all 12 words with exact font names (`Helvetica-Bold`, `Helvetica`), sizes (`18.0`, `12.0`), and bounding boxes. `pikepdf.parse_content_stream` exposed exact `Tf`, `Td`, `Tj` operators and `/F1`, `/F2` resources.
3. **Rotated + non-zero CropBox (`02_rotated_cropbox.pdf`, `Rotate=90`, `CropBox=[36, 36, 576, 756]`):**
   - **Critical finding:** `pdfplumber` computes word `size` from `char["height"]`, so on 90°-rotated text it split `"Rotated..."` into individual characters and misreported font size (`10.11`, `8.55`, `4.66` — actually glyph widths!).
   - `pikepdf` content-stream inspection preserved the true `/F2 14 Tf` font size and unrotated text string.
   - **Engineering rule confirmed:** The Parser Adapter must read `Tf` + `Tm`/`CTM` from PDF state / `pdfminer` char `matrix` & `adv` rather than trusting `pdfplumber`'s `word["size"]` on rotated pages, and our geometry module must explicitly normalize `Rotate` + `CropBox`.
4. **Split `TJ` kerning (`03_split_tj.pdf`):** `pikepdf` exposed `TJ` array `["Hello ", -40, "W", 20, "orld"]`, while `pdfplumber` reassembled words `"Hello"` and `"World"`. Confirms why native replacement cannot assume `1 line == 1 Tj string`.
5. **Native edit + independent validation round-trip (`01_native_simple_edited.pdf`):** `pikepdf` replaced `"Draft Baseline Document"` -> `"Approved Baseline v1.0"` in the content stream; independent reopen in **both** `pypdfium2` (PDFium) and `pdfplumber` confirmed page count, pixel render `(612, 792)`, presence of new text, and complete removal of old text.
