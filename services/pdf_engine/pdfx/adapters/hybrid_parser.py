"""Hybrid PDF Parser Adapter using pikepdf (structure/fonts/streams) + pdfplumber (glyph geometry)."""

from __future__ import annotations

import math
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pdfplumber
import pikepdf

from pdfx.exceptions import PdfxError
from pdfx.geometry.transforms import compute_visual_dimensions, ir_bbox_to_pdf, normalize_rotation, pdf_bbox_to_ir
from pdfx.ir.models import (
    BBox,
    BoxContainer,
    ConfidenceScores,
    DocumentIR,
    DocumentMetadata,
    ExtractedTextStyle,
    ImageElement,
    InferredTextStyle,
    LinkAnnotationElement,
    PageClass,
    PageGeometry,
    PageIR,
    SourceMapping,
    TextBlockElement,
    TextLine,
    TextSpan,
    TextStyle,
)
from pdfx.layout.pagination import detect_headers_footers_and_numbering
from pdfx.tables.extractor import extract_tables_from_plumber


_LIGATURES = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
}


def _normalize_text(s: str) -> str:
    for k, v in _LIGATURES.items():
        if k in s:
            s = s.replace(k, v)
    return s


def _to_bbox(raw_box: Any) -> Optional[BBox]:
    if not raw_box or len(raw_box) != 4:
        return None
    vals = [float(v) for v in raw_box]
    return (min(vals[0], vals[2]), min(vals[1], vals[3]), max(vals[0], vals[2]), max(vals[1], vals[3]))


def _color_to_hex(color: Any) -> Optional[str]:
    if color is None:
        return None
    if isinstance(color, (int, float)):
        g = max(0, min(255, int(round(float(color) * 255))))
        return f"#{g:02x}{g:02x}{g:02x}"
    if isinstance(color, (list, tuple)):
        if len(color) == 1:
            return _color_to_hex(color[0])
        if len(color) == 3:
            r, g, b = [max(0, min(255, int(round(float(c) * 255)))) for c in color]
            return f"#{r:02x}{g:02x}{b:02x}"
        if len(color) == 4:
            # Approximate CMYK -> RGB for UI display only
            c, m, y, k = [float(v) for v in color]
            r = int(round(255 * (1 - c) * (1 - k)))
            g = int(round(255 * (1 - m) * (1 - k)))
            b = int(round(255 * (1 - y) * (1 - k)))
            return f"#{max(0, min(255, r)):02x}{max(0, min(255, g)):02x}{max(0, min(255, b)):02x}"
    return None


def _true_char_font_size(char: Dict[str, Any]) -> float:
    """Compute true font size in points regardless of 0/90/180/270 rotation."""
    matrix = char.get("matrix")
    if matrix and len(matrix) >= 4:
        a, b = float(matrix[0]), float(matrix[1])
        # When |b| > |a|, text baseline runs vertically in visual space, so visual width == font height.
        if abs(b) > abs(a):
            return round(float(char.get("width", char.get("size", 12.0))), 2)
    if char.get("upright") is False and float(char.get("width", 0)) > 0:
        return round(float(char["width"]), 2)
    return round(float(char.get("size", 12.0)), 2)


def _infer_font_weight_italic(font_name: Optional[str]) -> Tuple[str, Optional[bool]]:
    if not font_name:
        return ("unknown", None)
    lower = font_name.lower()
    weight = "bold" if ("bold" in lower or "black" in lower or "heavy" in lower) else "normal"
    italic = "italic" in lower or "oblique" in lower
    return (weight, italic)


def _inspect_page_fonts(page: pikepdf.Page) -> Dict[str, Dict[str, Any]]:
    """Map PDF font base names & resource keys to embedded/subset/encoding metadata."""
    font_info: Dict[str, Dict[str, Any]] = {}
    resources = page.get("/Resources")
    if not resources or "/Font" not in resources:
        return font_info
    fonts_dict = resources["/Font"]
    for res_name, font_obj in fonts_dict.items():
        try:
            f = font_obj
            base_font = str(f.get("/BaseFont", "")).lstrip("/")
            is_subset = "+" in base_font[:8] if base_font else None
            encoding = str(f.get("/Encoding", "")) if "/Encoding" in f else None
            descriptor = f.get("/FontDescriptor")
            is_embedded = False
            if descriptor is not None:
                is_embedded = any(
                    k in descriptor for k in ("/FontFile", "/FontFile2", "/FontFile3")
                )
            info = {
                "font_resource": str(res_name).lstrip("/"),
                "base_font": base_font or None,
                "is_subset": is_subset,
                "is_embedded": is_embedded,
                "encoding": encoding.lstrip("/") if encoding else None,
            }
            font_info[str(res_name).lstrip("/")] = info
            if base_font:
                font_info[base_font] = info
        except Exception:  # noqa: BLE001
            continue
    return font_info


def _collect_text_operator_ranges(page: pikepdf.Page) -> List[Dict[str, Any]]:
    """Scan content stream to map literal Tj/TJ text operators for native editability detection."""
    entries: List[Dict[str, Any]] = []
    try:
        instructions = list(pikepdf.parse_content_stream(page))
    except Exception:  # noqa: BLE001
        return entries

    current_font: Optional[str] = None
    for idx, (operands, operator) in enumerate(instructions):
        op = str(operator)
        if op == "Tf" and len(operands) >= 1:
            current_font = str(operands[0]).lstrip("/")
        elif op == "Tj" and len(operands) == 1:
            entries.append(
                {
                    "op": "Tj",
                    "index": idx,
                    "text": str(operands[0]),
                    "font_resource": current_font,
                }
            )
        elif op == "TJ" and len(operands) == 1:
            parts = [str(item) for item in operands[0] if isinstance(item, pikepdf.String)]
            entries.append(
                {
                    "op": "TJ",
                    "index": idx,
                    "text": "".join(parts),
                    "font_resource": current_font,
                }
            )
    return entries


class HybridPdfParser:
    """Extracts typed IR v1.0 using pikepdf + pdfplumber."""

    def inspect_document(
        self,
        pdf_path: Path,
        doc_id: str,
        original_asset_id: str,
        sha256: str,
        password: Optional[str] = None,
    ) -> DocumentMetadata:
        try:
            pdf = pikepdf.open(pdf_path, password=password or "")
        except pikepdf.PasswordError as exc:
            raise PdfxError(
                code="PDF_PASSWORD_REQUIRED",
                message="This PDF is password-protected. Provide an authorized password to open it.",
                status_code=423,
            ) from exc
        except Exception as exc:  # noqa: BLE001
            raise PdfxError(
                code="PDF_PARSE_FAILED",
                message=f"Failed to parse PDF structure: {exc}",
                status_code=400,
            ) from exc

        try:
            warnings: List[str] = []
            has_acroform = "/AcroForm" in pdf.Root
            has_signatures = False

            if has_acroform:
                acro = pdf.Root["/AcroForm"]
                for field in acro.get("/Fields", []):
                    try:
                        if str(field.get("/FT", "")) == "/Sig":
                            has_signatures = True
                            break
                    except Exception:  # noqa: BLE001
                        continue
            if not has_signatures:
                for page in pdf.pages:
                    for annot in page.get("/Annots", []):
                        try:
                            if str(annot.get("/FT", "")) == "/Sig":
                                has_signatures = True
                                break
                        except Exception:  # noqa: BLE001
                            continue
                    if has_signatures:
                        break

            if pdf.is_encrypted:
                warnings.append("Document is encrypted; permissions and editing capabilities may be restricted.")
            if has_signatures:
                warnings.append(
                    "Document contains digital signature fields. Exporting edits will invalidate existing signatures."
                )
            if has_acroform:
                warnings.append("Document contains interactive AcroForm fields (preserved read-only in prototype).")

            return DocumentMetadata(
                id=doc_id,
                original_asset_id=original_asset_id,
                original_sha256=sha256,
                file_name=pdf_path.name,
                file_size_bytes=pdf_path.stat().st_size,
                page_count=len(pdf.pages),
                pdf_version=pdf.pdf_version,
                is_encrypted=pdf.is_encrypted,
                has_digital_signatures=has_signatures,
                has_acroform=has_acroform,
                document_version=1,
                analysis_status="pending",
                warnings=warnings,
            )
        finally:
            pdf.close()

    def extract_pages(self, pdf_path: Path, doc_id: str, password: Optional[str] = None) -> List[PageIR]:
        pages_ir: List[PageIR] = []
        with pikepdf.open(pdf_path, password=password or "") as pike_pdf, pdfplumber.open(
            pdf_path, password=password
        ) as plumber_pdf:
            for idx, (pike_page, plumber_page) in enumerate(zip(pike_pdf.pages, plumber_pdf.pages)):
                page_id = f"{doc_id}-p{idx}"
                media_box = _to_bbox(pike_page.MediaBox) or (0.0, 0.0, float(plumber_page.width), float(plumber_page.height))
                crop_box = _to_bbox(pike_page.get("/CropBox")) or media_box
                bleed_box = _to_bbox(pike_page.get("/BleedBox"))
                trim_box = _to_bbox(pike_page.get("/TrimBox"))
                art_box = _to_bbox(pike_page.get("/ArtBox"))
                rotation = normalize_rotation(int(pike_page.get("/Rotate", 0)))
                user_unit = float(pike_page.get("/UserUnit", 1.0))
                vw, vh = compute_visual_dimensions(crop_box, rotation, user_unit)

                geometry = PageGeometry(
                    media_box=media_box,
                    crop_box=crop_box,
                    bleed_box=bleed_box,
                    trim_box=trim_box,
                    art_box=art_box,
                    rotation=rotation,  # type: ignore[arg-type]
                    user_unit=user_unit,
                    visual_width=vw,
                    visual_height=vh,
                )

                # Offset between pdfplumber's rotated mediabox origin and rotated cropbox visual origin
                pb_mbox = _to_bbox(plumber_page.mediabox) or (0.0, 0.0, float(plumber_page.width), float(plumber_page.height))
                pb_cbox = _to_bbox(plumber_page.cropbox) or pb_mbox
                offset_x = pb_cbox[0] - pb_mbox[0]
                offset_y = pb_mbox[3] - pb_cbox[3]

                font_map = _inspect_page_fonts(pike_page)
                op_entries = _collect_text_operator_ranges(pike_page)

                tables = extract_tables_from_plumber(
                    plumber_page=plumber_page,
                    page_id=page_id,
                    offset_x=offset_x,
                    offset_y=offset_y,
                    visual_w=vw,
                    visual_h=vh,
                )
                text_blocks = self._extract_text_blocks(
                    chars=plumber_page.chars,
                    page_id=page_id,
                    geometry=geometry,
                    offset_x=offset_x,
                    offset_y=offset_y,
                    font_map=font_map,
                    op_entries=op_entries,
                )
                # Filter out text blocks whose centers fall inside detected table regions
                if tables:
                    filtered_blocks = []
                    for blk in text_blocks:
                        cx = (blk.bbox[0] + blk.bbox[2]) / 2.0
                        cy = (blk.bbox[1] + blk.bbox[3]) / 2.0
                        in_tbl = any(
                            t.bbox[0] <= cx <= t.bbox[2] and t.bbox[1] <= cy <= t.bbox[3]
                            for t in tables
                        )
                        if not in_tbl:
                            filtered_blocks.append(blk)
                    text_blocks = filtered_blocks

                self._attach_box_containers(
                    plumber_page=plumber_page,
                    text_blocks=text_blocks,
                    tables=tables,
                    geometry=geometry,
                    offset_x=offset_x,
                    offset_y=offset_y,
                )

                images = self._extract_images(
                    raw_images=plumber_page.images,
                    page_id=page_id,
                    geometry=geometry,
                    offset_x=offset_x,
                    offset_y=offset_y,
                )
                links = self._extract_links(pike_page, page_id, geometry)

                page_class = self._classify_page(text_blocks, images, pike_page, tables=tables)
                page_warnings: List[str] = []
                if page_class == "scanned_image":
                    page_warnings.append("Page appears to be scanned/image-only (OCR required for text editing).")
                elif page_class == "vector_outline":
                    page_warnings.append("Page contains vector shapes without extractable text.")

                pages_ir.append(
                    PageIR(
                        id=page_id,
                        index=idx,
                        displayed_page_number=str(idx + 1),
                        page_class=page_class,
                        geometry=geometry,
                        text_blocks=text_blocks,
                        images=images,
                        tables=tables,
                        links=links,
                        source_page_index=idx,
                        warnings=page_warnings,
                    )
                )
        return pages_ir

    def extract_document_ir(
        self,
        pdf_path: Path,
        doc_id: str,
        original_asset_id: str,
        sha256: str,
        password: Optional[str] = None,
    ) -> DocumentIR:
        meta = self.inspect_document(pdf_path, doc_id, original_asset_id, sha256, password=password)
        pages = self.extract_pages(pdf_path, doc_id, password=password)
        meta.analysis_status = "completed"
        doc_ir = DocumentIR(document=meta, pages=pages)
        return detect_headers_footers_and_numbering(doc_ir)

    def _extract_links(
        self,
        pike_page: pikepdf.Page,
        page_id: str,
        geometry: PageGeometry,
    ) -> List[LinkAnnotationElement]:
        links: List[LinkAnnotationElement] = []
        annots = pike_page.get("/Annots", [])
        for idx, annot in enumerate(annots):
            try:
                if str(annot.get("/Subtype", "")) != "/Link":
                    continue
                rect = _to_bbox(annot.get("/Rect"))
                if rect is None:
                    continue
                uri: Optional[str] = None
                action = annot.get("/A")
                if action is not None and "/URI" in action:
                    uri = str(action["/URI"])
                links.append(
                    LinkAnnotationElement(
                        id=f"{page_id}-lnk-{idx}",
                        page_id=page_id,
                        bbox=pdf_bbox_to_ir(rect, geometry),
                        raw_pdf_bbox=rect,
                        uri=uri,
                    )
                )
            except Exception:  # noqa: BLE001
                continue
        return links

    def _classify_page(
        self,
        text_blocks: List[TextBlockElement],
        images: List[ImageElement],
        pike_page: pikepdf.Page,
        tables: Optional[List[Any]] = None,
    ) -> PageClass:
        total_chars = sum(len(b.content.strip()) for b in text_blocks)
        has_tables = bool(tables)
        if (total_chars > 0 or has_tables) and len(images) > 0:
            return "mixed"
        if total_chars > 0 or has_tables:
            return "native_text"
        if len(images) > 0:
            return "scanned_image"
        try:
            ops = {str(op) for _, op in pikepdf.parse_content_stream(pike_page)}
            if ops & {"m", "l", "c", "re", "S", "f", "F"}:
                return "vector_outline"
        except Exception:  # noqa: BLE001
            pass
        return "unknown"

    def _extract_text_blocks(
        self,
        chars: List[Dict[str, Any]],
        page_id: str,
        geometry: PageGeometry,
        offset_x: float,
        offset_y: float,
        font_map: Dict[str, Dict[str, Any]],
        op_entries: List[Dict[str, Any]],
    ) -> List[TextBlockElement]:
        if not chars:
            return []

        # Group characters into visual lines by rounded baseline/top coordinate
        # When rotation is 90/270, pdfplumber already rotated the visual page coordinates!
        normalized_chars: List[Dict[str, Any]] = []
        for ch in chars:
            x0 = float(ch["x0"]) - offset_x
            x1 = float(ch["x1"]) - offset_x
            top = float(ch["top"]) - offset_y
            bottom = float(ch["bottom"]) - offset_y
            # Clip out characters completely outside visual CropBox
            if x1 < 0 or top > geometry.visual_height or x0 > geometry.visual_width or bottom < 0:
                continue
            normalized_chars.append(
                {
                    **ch,
                    "_x0": max(0.0, x0),
                    "_x1": min(geometry.visual_width, x1),
                    "_top": max(0.0, top),
                    "_bottom": min(geometry.visual_height, bottom),
                    "_size": _true_char_font_size(ch),
                }
            )

        if not normalized_chars:
            return []

        # Separate upright (horizontal in visual space) vs rotated-90/270 (vertical baseline in visual space)
        horiz_chars = [c for c in normalized_chars if c.get("upright", True)]
        vert_chars = [c for c in normalized_chars if not c.get("upright", True)]

        raw_lines: List[Tuple[bool, List[Dict[str, Any]]]] = []

        horiz_chars.sort(key=lambda c: (round(c["_top"] / 4.0), c["_x0"]))
        h_buckets: List[List[Dict[str, Any]]] = []
        for ch in horiz_chars:
            if not h_buckets:
                h_buckets.append([ch])
                continue
            prev_line = h_buckets[-1]
            prev_mid_y = sum((c["_top"] + c["_bottom"]) / 2.0 for c in prev_line) / len(prev_line)
            ch_mid_y = (ch["_top"] + ch["_bottom"]) / 2.0
            tol = max(3.0, ch["_size"] * 0.45)
            if abs(ch_mid_y - prev_mid_y) <= tol:
                prev_line.append(ch)
            else:
                h_buckets.append([ch])
        for b in h_buckets:
            b.sort(key=lambda c: c["_x0"])
            # Split horizontal lines across wide column/footer gaps (> 2.5x font size and >= 20pt)
            seg: List[Dict[str, Any]] = []
            for ch in b:
                if seg:
                    gap = ch["_x0"] - seg[-1]["_x1"]
                    if gap > max(20.0, ch["_size"] * 2.5):
                        raw_lines.append((True, seg))
                        seg = [ch]
                        continue
                seg.append(ch)
            if seg:
                raw_lines.append((True, seg))

        vert_chars.sort(key=lambda c: (round(c["_x0"] / 4.0), c["_top"]))
        v_buckets: List[List[Dict[str, Any]]] = []
        for ch in vert_chars:
            if not v_buckets:
                v_buckets.append([ch])
                continue
            prev_line = v_buckets[-1]
            prev_mid_x = sum((c["_x0"] + c["_x1"]) / 2.0 for c in prev_line) / len(prev_line)
            ch_mid_x = (ch["_x0"] + ch["_x1"]) / 2.0
            tol = max(3.0, ch["_size"] * 0.45)
            if abs(ch_mid_x - prev_mid_x) <= tol:
                prev_line.append(ch)
            else:
                v_buckets.append([ch])
        for b in v_buckets:
            b.sort(key=lambda c: c["_top"])
            raw_lines.append((False, b))

        # Construct TextLines
        lines: List[TextLine] = []
        for is_horiz, line_chars in raw_lines:
            spans = self._build_spans(line_chars, geometry, font_map, is_horizontal=is_horiz)
            if not spans:
                continue
            line_text = "".join(s.text for s in spans).strip()
            if not line_text:
                continue
            lx0 = min(s.bbox[0] for s in spans)
            ly0 = min(s.bbox[1] for s in spans)
            lx1 = max(s.bbox[2] for s in spans)
            ly1 = max(s.bbox[3] for s in spans)
            ir_bbox: BBox = (round(lx0, 2), round(ly0, 2), round(lx1, 2), round(ly1, 2))
            lines.append(
                TextLine(
                    id=str(uuid.uuid4()),
                    text=line_text,
                    bbox=ir_bbox,
                    raw_pdf_bbox=ir_bbox_to_pdf(ir_bbox, geometry),
                    baseline_y=round(ly1, 2),
                    spans=spans,
                )
            )

        # Group nearby lines into blocks (paragraph/heading blocks)
        blocks: List[List[TextLine]] = []
        for line in lines:
            if not blocks:
                blocks.append([line])
                continue
            prev_line = blocks[-1][-1]
            prev_h = max(6.0, prev_line.bbox[3] - prev_line.bbox[1])
            curr_h = max(6.0, line.bbox[3] - line.bbox[1])
            vertical_gap = line.bbox[1] - prev_line.bbox[3]
            x_overlap = min(prev_line.bbox[2], line.bbox[2]) - max(prev_line.bbox[0], line.bbox[0])
            similar_font = abs(prev_h - curr_h) <= max(2.5, prev_h * 0.25)
            if 0 <= vertical_gap <= prev_h * 0.9 and x_overlap > -20 and similar_font:
                blocks[-1].append(line)
            else:
                blocks.append([line])

        result_blocks: List[TextBlockElement] = []
        for idx, block_lines in enumerate(blocks):
            bx0 = min(l.bbox[0] for l in block_lines)
            by0 = min(l.bbox[1] for l in block_lines)
            bx1 = max(l.bbox[2] for l in block_lines)
            by1 = max(l.bbox[3] for l in block_lines)
            ir_bbox = (round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2))
            content = _normalize_text("\n".join(l.text for l in block_lines))
            # Pick dominant span style (weighted by character count) so a 1-char bold prefix like 'P' or '•' doesn't override the whole block
            all_spans = [sp for ln in block_lines for sp in ln.spans]
            dominant_span = max(all_spans, key=lambda s: len(s.text.strip())) if all_spans else block_lines[0].spans[0]
            lead_style = dominant_span.style.model_copy(deep=True)
            mid_x = (bx0 + bx1) / 2.0
            if len(block_lines) == 1 and abs(mid_x - (geometry.visual_width / 2.0)) <= 18.0:
                lead_style.inferred.alignment = "center"

            # Determine native editability via content-stream operator matching
            matched_ops = [
                op for op in op_entries if op["text"] and (op["text"].strip() in content or content.strip() in op["text"])
            ]
            warnings: List[str] = []
            is_subset = lead_style.extracted.is_subset
            if matched_ops and len(matched_ops) == 1 and matched_ops[0]["op"] == "Tj":
                editability = "native_editable"
                source_mapping = SourceMapping(
                    content_stream_index=0,
                    operator_range=(matched_ops[0]["index"], matched_ops[0]["index"]),
                    font_resource=matched_ops[0]["font_resource"] or lead_style.extracted.font_resource,
                )
            else:
                editability = "reconstructed_editable"
                source_mapping = SourceMapping(
                    content_stream_index=0,
                    font_resource=lead_style.extracted.font_resource,
                )
                if len(block_lines) > 1 or any(op["op"] == "TJ" for op in matched_ops):
                    warnings.append(
                        "Block spans multiple PDF operators or kerning arrays; edits use clean region reconstruction."
                    )

            if is_subset:
                warnings.append(
                    f"Source font '{lead_style.extracted.font_name}' is subsetted; replacement text may require font fallback."
                )

            result_blocks.append(
                TextBlockElement(
                    id=f"{page_id}-tb-{idx}",
                    page_id=page_id,
                    source_type="native_pdf",
                    editability=editability,  # type: ignore[arg-type]
                    layout_policy="flow",
                    bbox=ir_bbox,
                    raw_pdf_bbox=ir_bbox_to_pdf(ir_bbox, geometry),
                    content=content,
                    lines=block_lines,
                    style=lead_style,
                    source_mapping=source_mapping,
                    confidence=ConfidenceScores(
                        overall=0.95 if editability == "native_editable" else 0.88,
                        text=0.99,
                        geometry=0.96,
                        font=0.92 if lead_style.extracted.font_name else 0.5,
                        reading_order=0.85,
                    ),
                    warnings=warnings,
                )
            )
        return result_blocks

    def _build_spans(
        self,
        line_chars: List[Dict[str, Any]],
        geometry: PageGeometry,
        font_map: Dict[str, Dict[str, Any]],
        is_horizontal: bool = True,
    ) -> List[TextSpan]:
        spans: List[TextSpan] = []
        current_chars: List[Dict[str, Any]] = []
        current_key: Optional[Tuple[Any, ...]] = None

        def flush() -> None:
            if not current_chars:
                return
            text_parts: List[str] = []
            for i, ch in enumerate(current_chars):
                if i > 0:
                    gap = (
                        ch["_x0"] - current_chars[i - 1]["_x1"]
                        if is_horizontal
                        else ch["_top"] - current_chars[i - 1]["_bottom"]
                    )
                    # Insert space if gap along reading axis exceeds ~22% of font size
                    if gap > ch["_size"] * 0.22 and not current_chars[i - 1].get("text", "").endswith(" ") and not ch.get("text", "").startswith(" "):
                        text_parts.append(" ")
                text_parts.append(ch.get("text", ""))
            text = _normalize_text("".join(text_parts))
            sx0 = min(c["_x0"] for c in current_chars)
            sy0 = min(c["_top"] for c in current_chars)
            sx1 = max(c["_x1"] for c in current_chars)
            sy1 = max(c["_bottom"] for c in current_chars)
            ir_bbox: BBox = (round(sx0, 2), round(sy0, 2), round(sx1, 2), round(sy1, 2))
            first = current_chars[0]
            raw_font = first.get("fontname")
            fmeta = font_map.get(raw_font or "", {})
            font_name = fmeta.get("base_font") or raw_font
            weight, italic = _infer_font_weight_italic(font_name)
            fill_hex = _color_to_hex(first.get("non_stroking_color"))
            stroke_hex = _color_to_hex(first.get("stroking_color"))
            style = TextStyle(
                extracted=ExtractedTextStyle(
                    font_resource=fmeta.get("font_resource"),
                    font_name=font_name,
                    is_embedded=fmeta.get("is_embedded"),
                    is_subset=fmeta.get("is_subset"),
                    encoding=fmeta.get("encoding"),
                    font_size=first["_size"],
                    font_weight=weight,  # type: ignore[arg-type]
                    italic=italic,
                    fill_color=fill_hex,
                    stroke_color=stroke_hex,
                ),
                inferred=InferredTextStyle(
                    font_family_fallback="Helvetica" if not font_name else font_name.split("+")[-1].split("-")[0],
                    alignment="left",
                ),
            )
            spans.append(
                TextSpan(
                    id=str(uuid.uuid4()),
                    text=text,
                    bbox=ir_bbox,
                    raw_pdf_bbox=ir_bbox_to_pdf(ir_bbox, geometry),
                    baseline_y=round(sy1, 2),
                    style=style,
                    source_mapping=SourceMapping(font_resource=fmeta.get("font_resource")),
                )
            )

        for ch in line_chars:
            key = (ch.get("fontname"), ch["_size"], str(ch.get("non_stroking_color")))
            if current_key is None or key == current_key:
                current_chars.append(ch)
                current_key = key
            else:
                flush()
                current_chars = [ch]
                current_key = key
        flush()
        return spans

    def _extract_images(
        self,
        raw_images: List[Dict[str, Any]],
        page_id: str,
        geometry: PageGeometry,
        offset_x: float,
        offset_y: float,
    ) -> List[ImageElement]:
        images: List[ImageElement] = []
        for idx, img in enumerate(raw_images):
            x0 = max(0.0, float(img["x0"]) - offset_x)
            y0 = max(0.0, float(img["top"]) - offset_y)
            x1 = min(geometry.visual_width, float(img["x1"]) - offset_x)
            y1 = min(geometry.visual_height, float(img["bottom"]) - offset_y)
            if x1 <= x0 or y1 <= y0:
                continue
            ir_bbox: BBox = (round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2))
            src_size = img.get("srcsize")
            images.append(
                ImageElement(
                    id=f"{page_id}-img-{idx}",
                    page_id=page_id,
                    editability="reconstructed_editable",
                    bbox=ir_bbox,
                    original_bbox=ir_bbox,
                    raw_pdf_bbox=ir_bbox_to_pdf(ir_bbox, geometry),
                    width_px=int(src_size[0]) if src_size and len(src_size) == 2 else None,
                    height_px=int(src_size[1]) if src_size and len(src_size) == 2 else None,
                    colorspace=str(img.get("colorspace")) if img.get("colorspace") else None,
                    object_name=str(img.get("name")) if img.get("name") else None,
                    confidence=ConfidenceScores(
                        overall=0.95,
                        text=1.0,
                        geometry=0.95,
                        font=1.0,
                        reading_order=0.9,
                    ),
                )
            )
        return images

    def _attach_box_containers(
        self,
        plumber_page: Any,
        text_blocks: List[TextBlockElement],
        tables: List[Any],
        geometry: PageGeometry,
        offset_x: float,
        offset_y: float,
    ) -> None:
        """Detect shaded/bordered non-table rectangles or banners enclosing a text block."""
        vw, vh = geometry.visual_width, geometry.visual_height
        page_area = max(1.0, vw * vh)
        candidates: List[Tuple[float, BBox, Optional[str], Optional[str], float]] = []

        for shape in list(getattr(plumber_page, "rects", []) or []) + list(getattr(plumber_page, "curves", []) or []):
            x0 = max(0.0, float(shape["x0"]) - offset_x)
            y0 = max(0.0, float(shape["top"]) - offset_y)
            x1 = min(vw, float(shape["x1"]) - offset_x)
            y1 = min(vh, float(shape["bottom"]) - offset_y)
            w = x1 - x0
            h = y1 - y0
            if w < 36.0 or h < 12.0 or h > 260.0:
                continue
            if (w * h) > 0.75 * page_area:
                continue

            has_fill = bool(shape.get("fill", False))
            fill_hex = _color_to_hex(shape.get("non_stroking_color")) if has_fill else None
            if fill_hex == "#ffffff":
                fill_hex = None

            has_stroke = bool(shape.get("stroke", False))
            lw = float(shape.get("linewidth") or 0.0) if has_stroke else 0.0
            stroke_hex = _color_to_hex(shape.get("stroking_color")) if (has_stroke and lw > 0.0) else None
            if fill_hex is None and stroke_hex is None:
                continue

            box: BBox = (round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2))
            overlaps_table = any(
                max(box[0], t.bbox[0]) < min(box[2], t.bbox[2]) - 2.0
                and max(box[1], t.bbox[1]) < min(box[3], t.bbox[3]) - 2.0
                for t in tables
            )
            if overlaps_table:
                continue
            candidates.append((w * h, box, fill_hex, stroke_hex, round(lw, 2)))

        # Prefer tightest enclosing container when multiple shapes nest around the same block
        candidates.sort(key=lambda item: item[0])
        for _, cbox, fill_hex, stroke_hex, lw in candidates:
            inside = [
                tb
                for tb in text_blocks
                if (cbox[0] - 2.0) <= ((tb.bbox[0] + tb.bbox[2]) / 2.0) <= (cbox[2] + 2.0)
                and (cbox[1] - 2.0) <= ((tb.bbox[1] + tb.bbox[3]) / 2.0) <= (cbox[3] + 2.0)
            ]
            if len(inside) == 1 and inside[0].container is None:
                inside[0].container = BoxContainer(
                    bbox=cbox,
                    original_bbox=cbox,
                    fill_color=fill_hex,
                    stroke_color=stroke_hex,
                    stroke_width=lw,
                )
