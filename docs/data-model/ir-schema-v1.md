# Intermediate Representation (IR) Schema — v1.0 Draft

**Schema Version:** `1.0`  
**Design Rule:** Library-agnostic canonical model stored separately from the immutable original PDF.

---

## 1. Canonical Coordinate Convention
- **Unit:** PDF points (`1 pt = 1/72 inch`), scaled by page `user_unit` (default `1.0`).
- **IR Page-Local Coordinate System (Canonical):**
  - Origin `(0, 0)` is the **top-left corner of the visual page after applying `CropBox` and `rotation`**.
  - `+x` goes right, `+y` goes down.
  - Bounding boxes are `[x0, y0, x1, y1]` where `x0 <= x1` and `y0 <= y1`.
- **Rationale:** Matches browser canvas/SVG layout direction while retaining `raw_pdf_bbox` (PDF bottom-left user-space coordinates) and `page.geometry` (`media_box`, `crop_box`, `rotation`, `user_unit`) so the shared geometry module can deterministically convert in both directions without loss.

---

## 2. Top-Level Document Model

```json
{
  "schema_version": "1.0",
  "document": {
    "id": "uuid",
    "original_asset_id": "uuid",
    "original_sha256": "hex-string",
    "file_name": "report.pdf",
    "file_size_bytes": 124500,
    "page_count": 3,
    "pdf_version": "1.7",
    "is_encrypted": false,
    "has_digital_signatures": false,
    "document_version": 1,
    "analysis_status": "completed",
    "warnings": []
  },
  "pages": []
}
```

---

## 3. Page Model

| Field | Type | Description |
| --- | --- | --- |
| `id` | `string (uuid)` | Stable page identifier |
| `index` | `int` | 0-based page index |
| `displayed_page_number` | `string \| null` | Detected page label/number if present |
| `page_class` | `enum` | `native_text \| scanned_image \| mixed \| vector_outline \| unknown` |
| `geometry` | `PageGeometry` | `media_box`, `crop_box`, `bleed_box?`, `trim_box?`, `art_box?`, `rotation` (`0\|90\|180\|270`), `user_unit`, `visual_width`, `visual_height` |
| `layout_regions` | `LayoutRegion[]` | Inferred title, header, footer, column, table, body regions |
| `elements` | `IRElement[]` | Ordered list of typed page elements |

---

## 4. Element Types & Required Fields

### Supported `type` Values
- **MVP:** `text_block`, `text_line`, `text_span`, `image`, `vector_shape`, `annotation`, `form_field`, `link`
- **Phase 2+:** `glyph_run`, `table`, `table_row`, `table_cell`, `header_candidate`, `footer_candidate`, `page_number_candidate`, `layout_region`

### Common Element Envelope
```json
{
  "id": "elem-uuid",
  "type": "text_block",
  "page_id": "page-uuid",
  "source_type": "native_pdf | inferred | ocr | reconstructed",
  "editability": "native_editable | reconstructed_editable | ocr_editable | limited | unsupported",
  "editability_reason": "Optional explanation when limited/unsupported",
  "layout_policy": "fixed | flexible | flow | protected | repeated",
  "bbox": [72.0, 96.0, 420.0, 118.0],
  "raw_pdf_bbox": [72.0, 723.89, 420.0, 745.89],
  "confidence": {
    "overall": 0.96,
    "text": 1.0,
    "geometry": 0.98,
    "font": 0.85,
    "reading_order": 0.95
  },
  "source_mapping": {
    "object_id": "12 0 R",
    "content_stream_index": 0,
    "operator_range": [14, 21],
    "font_resource": "F1"
  },
  "warnings": []
}
```

### `text_block` Additional Fields
- `content`: `string` (normalized text)
- `lines`: `TextLine[]` (each containing `bbox`, `baseline_y`, `spans: TextSpan[]`)
- `style`:
  - `extracted`: `font_resource`, `font_name`, `is_embedded`, `is_subset`, `encoding`, `font_size`, `font_weight` (`normal|bold|unknown`), `italic` (`bool|null`), `fill_color`, `stroke_color`, `rendering_mode`, `char_spacing`, `word_spacing`, `horizontal_scaling`, `leading`, `text_rise`, `opacity`
  - `inferred`: `font_family_fallback`, `alignment` (`left|center|right|justify|unknown`), `line_height`
- **Rule:** Never collapse `extracted` (facts from PDF) and `inferred` (layout/OCR heuristics) into a single unattributed field. Missing font metrics must be `null` / `"unknown"`, never fabricated.

---

## 5. Schema Versioning & Migration
- Every persisted IR payload carries `"schema_version": "1.0"`.
- Breaking schema updates increment major version (`2.0`) and require an explicit pure-function migrator `migrate_ir(payload)` tested against fixture snapshots.
