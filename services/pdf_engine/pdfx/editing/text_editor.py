"""Hybrid text, table, image, reflow, and page-tree editing & validated PDF export engine."""

from __future__ import annotations

import io
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pdfplumber
import pikepdf
from PIL import Image

from pdfx.adapters.pypdfium_renderer import PyPdfiumValidator
from pdfx.exceptions import PdfxError
from pdfx.geometry.transforms import ir_bbox_to_pdf
from pdfx.ir.models import (
    BBox,
    ConfidenceScores,
    DocumentIR,
    ExtractedTextStyle,
    ImageElement,
    InferredTextStyle,
    PageIR,
    SourceMapping,
    TableElement,
    TextBlockElement,
    TextLine,
    TextSpan,
    TextStyle,
)
from pdfx.layout.pagination import (
    create_continuation_page,
    delete_page_safely,
    paginate_overflowing_table,
    reflow_page_blocks_and_paginate,
)
from pdfx.images.editor import apply_image_operation
from pdfx.tables.extractor import apply_table_operation, recalculate_table_layout


_NARROW = set("ilIjtfkr.,;:'\"!|()[] ")
_WIDE = set("MWmwGOQD@%&")


def estimate_text_width_pt(
    text: str,
    font_size: float,
    is_bold: bool = False,
    char_spacing: float = 0.0,
    horizontal_scaling: float = 100.0,
) -> float:
    """Measure string width in PDF points using glyph class widths and PDF text state."""
    if not text:
        return 0.0
    total_em = 0.0
    for ch in text:
        if ch in _NARROW:
            w = 0.30
        elif ch in _WIDE:
            w = 0.80
        elif ch.isupper():
            w = 0.68
        elif ch.isdigit():
            w = 0.56
        else:
            w = 0.53
        if is_bold:
            w *= 1.06
        total_em += w
    scale = (horizontal_scaling or 100.0) / 100.0
    return (total_em * font_size + max(0, len(text) - 1) * char_spacing) * scale


def wrap_text_to_width(
    text: str,
    max_width_pt: float,
    font_size: float,
    is_bold: bool = False,
) -> List[str]:
    """Word-wrap text cleanly to fit within max_width_pt without shrinking font size."""
    paragraphs = text.split("\n")
    wrapped_lines: List[str] = []
    for para in paragraphs:
        words = para.split(" ")
        if not words:
            wrapped_lines.append("")
            continue
        current = words[0]
        for word in words[1:]:
            candidate = f"{current} {word}" if current else word
            if estimate_text_width_pt(candidate, font_size, is_bold=is_bold) <= max_width_pt:
                current = candidate
            else:
                wrapped_lines.append(current)
                current = word
        wrapped_lines.append(current)
    return wrapped_lines


def _hex_to_rgb_floats(hex_color: Optional[str]) -> Tuple[float, float, float]:
    if not hex_color or not hex_color.startswith("#") or len(hex_color) != 7:
        return (0.0, 0.0, 0.0)
    r = int(hex_color[1:3], 16) / 255.0
    g = int(hex_color[3:5], 16) / 255.0
    b = int(hex_color[5:7], 16) / 255.0
    return (round(r, 4), round(g, 4), round(b, 4))


def _pick_standard_font_name(weight: str, italic: Optional[bool], source_font_name: Optional[str] = None) -> str:
    lower = (source_font_name or "").lower()
    if any(k in lower for k in ("times", "serif", "georgia", "cambria", "garamond", "palatino")):
        if weight == "bold" and italic:
            return "Times-BoldItalic"
        if weight == "bold":
            return "Times-Bold"
        if italic:
            return "Times-Italic"
        return "Times-Roman"
    if any(k in lower for k in ("courier", "mono", "consolas", "menlo")):
        if weight == "bold" and italic:
            return "Courier-BoldOblique"
        if weight == "bold":
            return "Courier-Bold"
        if italic:
            return "Courier-Oblique"
        return "Courier"
    if weight == "bold" and italic:
        return "Helvetica-BoldOblique"
    if weight == "bold":
        return "Helvetica-Bold"
    if italic:
        return "Helvetica-Oblique"
    return "Helvetica"


def _ensure_font_resource(pdf: pikepdf.Pdf, page: pikepdf.Page, base_font: str) -> str:
    if "/Resources" not in page:
        page.Resources = pikepdf.Dictionary()
    if "/Font" not in page.Resources:
        page.Resources["/Font"] = pikepdf.Dictionary()
    fonts = page.Resources["/Font"]
    for key, font_obj in fonts.items():
        try:
            if str(font_obj.get("/BaseFont", "")).lstrip("/") == base_font:
                return str(key).lstrip("/")
        except Exception:  # noqa: BLE001
            continue
    idx = 1
    while f"/PDFX_F{idx}" in fonts:
        idx += 1
    res_name = f"PDFX_F{idx}"
    fonts[f"/{res_name}"] = pikepdf.Dictionary(
        Type=pikepdf.Name.Font,
        Subtype=pikepdf.Name.Type1,
        BaseFont=pikepdf.Name(f"/{base_font}"),
        Encoding=pikepdf.Name.WinAnsiEncoding,
    )
    return res_name


def _embed_image_xobject(
    pdf: pikepdf.Pdf,
    page: pikepdf.Page,
    img_path: Path,
    crop_norm: Optional[Tuple[float, float, float, float]] = None,
) -> str:
    """Embed a PNG/JPEG (preserving transparency via SMask) into page /Resources/XObject."""
    if "/Resources" not in page:
        page.Resources = pikepdf.Dictionary()
    if "/XObject" not in page.Resources:
        page.Resources["/XObject"] = pikepdf.Dictionary()
    xobjs = page.Resources["/XObject"]

    idx = 1
    while f"/PDFX_IMG{idx}" in xobjs:
        idx += 1
    name = f"PDFX_IMG{idx}"

    with Image.open(img_path) as im:
        if crop_norm is not None:
            cx0, cy0, cx1, cy1 = crop_norm
            im = im.crop((
                int(round(cx0 * im.width)),
                int(round(cy0 * im.height)),
                int(round(cx1 * im.width)),
                int(round(cy1 * im.height)),
            ))
        has_alpha = im.mode in ("RGBA", "LA") or ("transparency" in im.info)
        if has_alpha:
            rgba = im.convert("RGBA")
            rgb = rgba.convert("RGB")
            alpha = rgba.getchannel("A")
            rgb_bytes = rgb.tobytes()
            alpha_bytes = alpha.tobytes()
            smask = pdf.make_stream(alpha_bytes)
            smask[pikepdf.Name.Type] = pikepdf.Name.XObject
            smask[pikepdf.Name.Subtype] = pikepdf.Name.Image
            smask[pikepdf.Name.Width] = rgb.width
            smask[pikepdf.Name.Height] = rgb.height
            smask[pikepdf.Name.ColorSpace] = pikepdf.Name.DeviceGray
            smask[pikepdf.Name.BitsPerComponent] = 8
            img_stream = pdf.make_stream(rgb_bytes)
            img_stream[pikepdf.Name.SMask] = pdf.make_indirect(smask)
        else:
            rgb = im.convert("RGB")
            img_stream = pdf.make_stream(rgb.tobytes())

        img_stream[pikepdf.Name.Type] = pikepdf.Name.XObject
        img_stream[pikepdf.Name.Subtype] = pikepdf.Name.Image
        img_stream[pikepdf.Name.Width] = rgb.width
        img_stream[pikepdf.Name.Height] = rgb.height
        img_stream[pikepdf.Name.ColorSpace] = pikepdf.Name.DeviceRGB
        img_stream[pikepdf.Name.BitsPerComponent] = 8
        xobjs[f"/{name}"] = pdf.make_indirect(img_stream)
    return name


_LIGATURES = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
}


def _normalize_for_pdf(txt: str) -> str:
    for k, v in _LIGATURES.items():
        if k in txt:
            txt = txt.replace(k, v)
    return txt


def _escape_pdf_text(txt: str) -> str:
    txt = _normalize_for_pdf(txt)
    return txt.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _encode_pdf_bytes(s: str) -> bytes:
    return s.encode("cp1252", errors="replace")


def _mul_matrix(m1: List[float], m2: List[float]) -> List[float]:
    """Multiply two 2D affine matrices [a, b, c, d, e, f] in row-vector form (m1 * m2)."""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return [
        a1 * a2 + b1 * c2,
        a1 * b2 + b1 * d2,
        c1 * a2 + d1 * c2,
        c1 * b2 + d1 * d2,
        e1 * a2 + f1 * c2 + e2,
        e1 * b2 + f1 * d2 + f2,
    ]


def _track_text_operator_positions(instructions: List[Tuple[List[object], object]]) -> Dict[int, Tuple[float, float]]:
    """Return {instruction_idx: (pdf_x, pdf_y)} baseline origin in PDF user space for every Tj/TJ."""
    ctm: List[float] = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
    ctm_stack: List[List[float]] = []
    tm: List[float] = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
    tlm: List[float] = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
    tl = 0.0
    positions: Dict[int, Tuple[float, float]] = {}

    for idx, (operands, operator) in enumerate(instructions):
        op = str(operator)
        if op == "q":
            ctm_stack.append(list(ctm))
        elif op == "Q":
            if ctm_stack:
                ctm = ctm_stack.pop()
        elif op == "cm" and len(operands) == 6:
            m = [float(x) for x in operands]
            ctm = _mul_matrix(m, ctm)
        elif op == "BT":
            tm = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
            tlm = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
        elif op == "Tm" and len(operands) == 6:
            tm = [float(x) for x in operands]
            tlm = list(tm)
        elif op == "TL" and len(operands) == 1:
            tl = float(operands[0])
        elif op in ("Td", "TD") and len(operands) == 2:
            tx, ty = float(operands[0]), float(operands[1])
            if op == "TD":
                tl = -ty
            tlm = _mul_matrix([1.0, 0.0, 0.0, 1.0, tx, ty], tlm)
            tm = list(tlm)
        elif op == "T*":
            tlm = _mul_matrix([1.0, 0.0, 0.0, 1.0, 0.0, -tl], tlm)
            tm = list(tlm)
        elif op in ("Tj", "TJ"):
            # Combined matrix: text space -> PDF user space
            combined = _mul_matrix(tm, ctm)
            positions[idx] = (combined[4], combined[5])
    return positions


def _transform_point(pt: Tuple[float, float], ctm: List[float]) -> Tuple[float, float]:
    x, y = pt
    return (x * ctm[0] + y * ctm[2] + ctm[4], x * ctm[1] + y * ctm[3] + ctm[5])


def _track_shape_ops_to_remove(
    instructions: List[Tuple[List[object], object]],
    removed_boxes: List[BBox],
) -> set[int]:
    """Identify non-clipping vector fill/stroke path sequences inside removed container boxes."""
    if not removed_boxes:
        return set()
    ctm: List[float] = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
    ctm_stack: List[List[float]] = []
    path_pts: List[Tuple[float, float]] = []
    path_start_idx: Optional[int] = None
    saw_clip = False
    to_remove: set[int] = set()

    for idx, (operands, operator) in enumerate(instructions):
        op = str(operator)
        if op == "q":
            ctm_stack.append(list(ctm))
        elif op == "Q":
            if ctm_stack:
                ctm = ctm_stack.pop()
        elif op == "cm" and len(operands) == 6:
            ctm = _mul_matrix([float(x) for x in operands], ctm)
        elif op in ("re", "m", "l", "c", "v", "y", "h"):
            if path_start_idx is None:
                path_start_idx = idx
            if op == "re" and len(operands) == 4:
                rx, ry, rw, rh = [float(v) for v in operands]
                for cx, cy in ((rx, ry), (rx + rw, ry), (rx, ry + rh), (rx + rw, ry + rh)):
                    path_pts.append(_transform_point((cx, cy), ctm))
            elif op in ("m", "l") and len(operands) == 2:
                path_pts.append(_transform_point((float(operands[0]), float(operands[1])), ctm))
            elif op in ("c", "v", "y") and len(operands) >= 4:
                for pi in range(0, len(operands) - 1, 2):
                    path_pts.append(_transform_point((float(operands[pi]), float(operands[pi + 1])), ctm))
        elif op in ("W", "W*"):
            saw_clip = True
        elif op == "n":
            path_pts = []
            path_start_idx = None
            saw_clip = False
        elif op in ("f", "F", "f*", "S", "s", "B", "B*", "b", "b*"):
            if not saw_clip and path_pts and path_start_idx is not None:
                xs = [p[0] for p in path_pts]
                ys = [p[1] for p in path_pts]
                bx0, by0, bx1, by1 = min(xs), min(ys), max(xs), max(ys)
                if any(
                    bx0 >= rx0 - 4.0 and by0 >= ry0 - 4.0 and bx1 <= rx1 + 4.0 and by1 <= ry1 + 4.0
                    for rx0, ry0, rx1, ry1 in removed_boxes
                ):
                    for oi in range(path_start_idx, idx + 1):
                        # Only remove path/paint/color-inside-path ops (keep any q/Q intact)
                        sub_op = str(instructions[oi][1])
                        if sub_op not in ("q", "Q", "cm"):
                            to_remove.add(oi)
            path_pts = []
            path_start_idx = None
            saw_clip = False

    return to_remove


def apply_edit_to_ir(
    doc_ir: DocumentIR,
    page_index: int,
    element_id: Optional[str],
    operation_type: str,
    new_text: Optional[str] = None,
    font_size: Optional[float] = None,
    fill_color: Optional[str] = None,
    font_weight: Optional[str] = None,
    italic: Optional[bool] = None,
    alignment: Optional[str] = None,
    line_height: Optional[float] = None,
    bbox: Optional[BBox] = None,
    allow_local_reflow: bool = True,
    allow_page_reconstruction: bool = True,
    row_index: Optional[int] = None,
    col_index: Optional[int] = None,
    has_header_row: Optional[bool] = None,
    asset_path: Optional[Path] = None,
    preserve_aspect_ratio: bool = True,
    crop_norm: Optional[Tuple[float, float, float, float]] = None,
    force: bool = False,
    scope: str = "box",
) -> Tuple[DocumentIR, Dict[str, object]]:
    """Unified edit dispatcher covering text, layout/pagination, tables, and images."""
    updated = doc_ir.model_copy(deep=True)
    warnings: List[str] = []

    # Page-level operations
    if operation_type == "insert_page":
        new_p = create_continuation_page(updated, page_index)
        updated.document.document_version += 1
        return updated, {
            "element_id": new_p.id,
            "layout_strategy": "insert_page",
            "affected_pages": [new_p.index],
            "warnings": warnings,
        }

    if operation_type == "delete_page":
        delete_page_safely(updated, page_index, force=force)
        return updated, {
            "element_id": None,
            "layout_strategy": "delete_page",
            "affected_pages": [max(0, page_index - 1)],
            "warnings": warnings,
        }

    if page_index < 0 or page_index >= len(updated.pages):
        raise PdfxError("ELEMENT_NOT_FOUND", f"Page index {page_index} does not exist.", status_code=404)

    page = updated.pages[page_index]

    # Table operations
    if operation_type in (
        "insert_table",
        "edit_table_cell",
        "insert_table_row",
        "delete_table_row",
        "insert_table_column",
        "delete_table_column",
        "move_table",
        "resize_table",
    ):
        tbl, strat = apply_table_operation(
            page,
            table_id=element_id,
            operation_type=operation_type,
            row_index=row_index,
            col_index=col_index,
            text=new_text,
            bbox=bbox,
            has_header_row=has_header_row,
        )
        affected = paginate_overflowing_table(updated, page_index, tbl) if allow_page_reconstruction else [page_index]
        updated.document.document_version += 1
        return updated, {
            "element_id": tbl.id,
            "layout_strategy": strat,
            "affected_pages": affected,
            "warnings": tbl.warnings,
        }

    # Image operations
    if operation_type in (
        "insert_image",
        "replace_image",
        "move_image",
        "resize_image",
        "crop_image",
        "delete_image",
    ):
        img_el, strat = apply_image_operation(
            page,
            operation_type=operation_type,
            image_id=element_id,
            asset_path=asset_path,
            bbox=bbox,
            preserve_aspect_ratio=preserve_aspect_ratio,
            crop_norm=crop_norm,
        )
        updated.document.document_version += 1
        return updated, {
            "element_id": img_el.id if img_el else element_id,
            "layout_strategy": strat,
            "affected_pages": [page_index],
            "warnings": img_el.warnings if img_el else [],
        }

    # Text block operations
    return _apply_text_block_edit(
        updated,
        page_index=page_index,
        element_id=element_id,
        operation_type=operation_type,
        new_text=new_text,
        font_size=font_size,
        fill_color=fill_color,
        font_weight=font_weight,
        italic=italic,
        alignment=alignment,
        line_height=line_height,
        bbox=bbox,
        allow_local_reflow=allow_local_reflow,
        allow_page_reconstruction=allow_page_reconstruction,
        scope=scope,
    )


def apply_text_edit_to_ir(
    doc_ir: DocumentIR,
    page_index: int,
    element_id: Optional[str],
    operation_type: str,
    new_text: Optional[str] = None,
    font_size: Optional[float] = None,
    fill_color: Optional[str] = None,
    font_weight: Optional[str] = None,
    italic: Optional[bool] = None,
    bbox: Optional[BBox] = None,
    allow_local_reflow: bool = True,
) -> Tuple[DocumentIR, Dict[str, object]]:
    """Backward-compatible entry point for text edits."""
    return apply_edit_to_ir(
        doc_ir=doc_ir,
        page_index=page_index,
        element_id=element_id,
        operation_type=operation_type,
        new_text=new_text,
        font_size=font_size,
        fill_color=fill_color,
        font_weight=font_weight,
        italic=italic,
        bbox=bbox,
        allow_local_reflow=allow_local_reflow,
    )


def paste_element_to_ir(
    target_ir: DocumentIR,
    target_page_index: int,
    element_type: str,
    element_data: Dict[str, Any],
    x: Optional[float] = None,
    y: Optional[float] = None,
    pasted_asset_path: Optional[Path] = None,
    default_offset: Tuple[float, float] = (0.0, 0.0),
) -> Tuple[DocumentIR, Dict[str, object]]:
    """Paste a previously copied text block, table, or image onto any page of any document."""
    updated = target_ir.model_copy(deep=True)
    if target_page_index < 0 or target_page_index >= len(updated.pages):
        raise PdfxError("ELEMENT_NOT_FOUND", f"Page index {target_page_index} does not exist.", status_code=404)

    page: PageIR = updated.pages[target_page_index]
    page_w = page.geometry.visual_width
    page_h = page.geometry.visual_height
    src_box = element_data.get("bbox", (72.0, 72.0, 220.0, 100.0))
    raw_x = x if x is not None else float(src_box[0]) + default_offset[0]
    raw_y = y if y is not None else float(src_box[1]) + default_offset[1]

    if element_type == "text_block":
        tb = TextBlockElement.model_validate(element_data).model_copy(deep=True)
        has_box = tb.container is not None
        anchor_box = tb.container.bbox if tb.container is not None else tb.bbox
        orig_w = max(24.0, anchor_box[2] - anchor_box[0])
        orig_h = max(14.0, anchor_box[3] - anchor_box[1])
        target_w = min(orig_w, max(40.0, page_w - 24.0))
        paste_raw_x = x if x is not None else float(anchor_box[0]) + default_offset[0]
        paste_raw_y = y if y is not None else float(anchor_box[1]) + default_offset[1]
        nx0 = round(max(0.0, min(max(0.0, page_w - target_w), paste_raw_x)), 2)
        ny0 = round(max(0.0, min(max(0.0, page_h - orig_h), paste_raw_y)), 2)
        dx = round(nx0 - anchor_box[0], 2)
        dy = round(ny0 - anchor_box[1], 2)
        new_id = f"{page.id}-tb-{uuid.uuid4().hex[:8]}"

        if has_box and tb.container is not None:
            raw_pad_l = max(4.0, round(tb.bbox[0] - tb.container.bbox[0], 2))
            pad_t = max(3.0, round(tb.bbox[1] - tb.container.bbox[1], 2))
            raw_pad_r = max(4.0, round(tb.container.bbox[2] - tb.bbox[2], 2))
            pad_b = max(3.0, round(tb.container.bbox[3] - tb.bbox[3], 2))
            tb_align = tb.style.inferred.alignment or "left"
            if tb_align == "right":
                pad_r = raw_pad_r
                pad_l = min(raw_pad_l, max(8.0, raw_pad_r))
            elif tb_align == "center":
                pad_l = min(raw_pad_l, 16.0)
                pad_r = min(raw_pad_r, 16.0)
            else:
                pad_l = raw_pad_l
                pad_r = min(raw_pad_r, max(8.0, raw_pad_l))
            if abs(target_w - orig_w) <= 2.0 and tb.lines:
                tb.container.bbox = (nx0, ny0, round(nx0 + orig_w, 2), round(ny0 + orig_h, 2))
                tb.container.original_bbox = None
                final_box: BBox = (
                    round(tb.bbox[0] + dx, 2),
                    round(tb.bbox[1] + dy, 2),
                    round(tb.bbox[2] + dx, 2),
                    round(tb.bbox[3] + dy, 2),
                )
                for ln in tb.lines:
                    ln.id = uuid.uuid4().hex
                    ln.bbox = (round(ln.bbox[0] + dx, 2), round(ln.bbox[1] + dy, 2), round(ln.bbox[2] + dx, 2), round(ln.bbox[3] + dy, 2))
                    ln.raw_pdf_bbox = ir_bbox_to_pdf(ln.bbox, page.geometry)
                    ln.baseline_y = round(ln.baseline_y + dy, 2)
                    for sp in ln.spans:
                        sp.id = uuid.uuid4().hex
                        sp.source_mapping = SourceMapping()
                        sp.bbox = (round(sp.bbox[0] + dx, 2), round(sp.bbox[1] + dy, 2), round(sp.bbox[2] + dx, 2), round(sp.bbox[3] + dy, 2))
                        sp.raw_pdf_bbox = ir_bbox_to_pdf(sp.bbox, page.geometry)
                        sp.baseline_y = round(sp.baseline_y + dy, 2)
            else:
                fs = tb.style.extracted.font_size or 12.0
                lh = tb.style.inferred.line_height or fs * 1.25
                is_bold = tb.style.extracted.font_weight == "bold"
                inner_w = max(24.0, target_w - pad_l - pad_r)
                wrapped = wrap_text_to_width(tb.content or "Text", inner_w, fs, is_bold=is_bold)
                inner_h = max(lh, len(wrapped) * lh)
                final_box = (round(nx0 + pad_l, 2), round(ny0 + pad_t, 2), round(nx0 + pad_l + inner_w, 2), round(ny0 + pad_t + inner_h, 2))
                c_h = max(orig_h, round(inner_h + pad_t + pad_b, 2))
                tb.container.bbox = (nx0, ny0, round(nx0 + target_w, 2), round(ny0 + c_h, 2))
                tb.container.original_bbox = None
                tb.content = "\n".join(wrapped)
                tb.lines = _build_ir_lines(wrapped, final_box, fs, lh, tb.style, page)
        elif abs(target_w - orig_w) <= 2.0 and tb.lines:
            final_box = (nx0, ny0, round(nx0 + orig_w, 2), round(ny0 + orig_h, 2))
            for ln in tb.lines:
                ln.id = uuid.uuid4().hex
                ln.bbox = (
                    round(ln.bbox[0] + dx, 2),
                    round(ln.bbox[1] + dy, 2),
                    round(ln.bbox[2] + dx, 2),
                    round(ln.bbox[3] + dy, 2),
                )
                ln.raw_pdf_bbox = ir_bbox_to_pdf(ln.bbox, page.geometry)
                ln.baseline_y = round(ln.baseline_y + dy, 2)
                for sp in ln.spans:
                    sp.id = uuid.uuid4().hex
                    sp.source_mapping = SourceMapping()
                    sp.bbox = (
                        round(sp.bbox[0] + dx, 2),
                        round(sp.bbox[1] + dy, 2),
                        round(sp.bbox[2] + dx, 2),
                        round(sp.bbox[3] + dy, 2),
                    )
                    sp.raw_pdf_bbox = ir_bbox_to_pdf(sp.bbox, page.geometry)
                    sp.baseline_y = round(sp.baseline_y + dy, 2)
        else:
            fs = tb.style.extracted.font_size or 12.0
            lh = tb.style.inferred.line_height or fs * 1.25
            is_bold = tb.style.extracted.font_weight == "bold"
            wrapped = wrap_text_to_width(tb.content or "Text", target_w, fs, is_bold=is_bold)
            new_h = max(orig_h, len(wrapped) * lh)
            final_box = (nx0, ny0, round(nx0 + target_w, 2), round(ny0 + new_h, 2))
            tb.content = "\n".join(wrapped)
            tb.lines = _build_ir_lines(wrapped, final_box, fs, lh, tb.style, page)

        tb.id = new_id
        tb.page_id = page.id
        tb.source_type = "reconstructed"
        tb.editability = "reconstructed_editable"
        tb.source_mapping = SourceMapping()
        tb.bbox = final_box
        tb.raw_pdf_bbox = ir_bbox_to_pdf(final_box, page.geometry)
        page.text_blocks.append(tb)
        updated.document.document_version += 1
        return updated, {
            "element_id": new_id,
            "layout_strategy": "paste_text",
            "affected_pages": [target_page_index],
            "warnings": [],
        }

    if element_type == "table":
        tbl = TableElement.model_validate(element_data).model_copy(deep=True)
        new_id = f"{page.id}-tbl-{uuid.uuid4().hex[:6]}"
        if not tbl.col_widths:
            tbl.col_widths = [max(24.0, round((tbl.bbox[2] - tbl.bbox[0]) / max(1, tbl.col_count), 2))] * tbl.col_count
        if not tbl.row_heights:
            tbl.row_heights = [max(18.0, round((tbl.bbox[3] - tbl.bbox[1]) / max(1, tbl.row_count), 2))] * tbl.row_count
        total_w = sum(tbl.col_widths)
        if total_w > max(80.0, page_w - 16.0):
            s = max(0.3, (page_w - 16.0) / total_w)
            tbl.col_widths = [round(max(24.0, w * s), 2) for w in tbl.col_widths]
            total_w = sum(tbl.col_widths)
        total_h = sum(tbl.row_heights)
        nx0 = round(max(0.0, min(max(0.0, page_w - total_w), raw_x)), 2)
        ny0 = round(max(0.0, min(max(0.0, page_h - min(total_h, page_h * 0.85)), raw_y)), 2)
        tbl.id = new_id
        tbl.page_id = page.id
        tbl.source_type = "reconstructed"
        tbl.editability = "reconstructed_editable"
        tbl.original_bbox = None
        tbl.bbox = (nx0, ny0, round(nx0 + total_w, 2), round(ny0 + total_h, 2))
        for cell in tbl.cells:
            cell.id = f"{new_id}-r{cell.row_index}-c{cell.col_index}-{uuid.uuid4().hex[:4]}"
        recalculate_table_layout(tbl, only_expand_row=-1)
        page.tables.append(tbl)
        affected = paginate_overflowing_table(updated, target_page_index, tbl)
        updated.document.document_version += 1
        return updated, {
            "element_id": new_id,
            "layout_strategy": "paste_table",
            "affected_pages": affected,
            "warnings": tbl.warnings,
        }

    if element_type == "image":
        im = ImageElement.model_validate(element_data).model_copy(deep=True)
        orig_w = max(16.0, im.bbox[2] - im.bbox[0])
        orig_h = max(16.0, im.bbox[3] - im.bbox[1])
        target_w, target_h = orig_w, orig_h
        if target_w > max(32.0, page_w - 16.0):
            s = (page_w - 16.0) / target_w
            target_w *= s
            target_h *= s
        nx0 = round(max(0.0, min(max(0.0, page_w - target_w), raw_x)), 2)
        ny0 = round(max(0.0, min(max(0.0, page_h - target_h), raw_y)), 2)
        final_box = (nx0, ny0, round(nx0 + target_w, 2), round(ny0 + target_h, 2))
        new_id = f"{page.id}-img-{uuid.uuid4().hex[:6]}"
        im.id = new_id
        im.page_id = page.id
        im.source_type = "reconstructed"
        im.editability = "reconstructed_editable"
        im.bbox = final_box
        im.original_bbox = None
        im.raw_pdf_bbox = ir_bbox_to_pdf(final_box, page.geometry)
        im.object_name = None
        if pasted_asset_path is not None:
            im.asset_path = str(pasted_asset_path)
        page.images.append(im)
        updated.document.document_version += 1
        return updated, {
            "element_id": new_id,
            "layout_strategy": "paste_image",
            "affected_pages": [target_page_index],
            "warnings": im.warnings,
        }

    raise PdfxError("INVALID_FILE", f"Cannot paste element type '{element_type}'.", status_code=400)


def _apply_text_block_edit(
    updated: DocumentIR,
    page_index: int,
    element_id: Optional[str],
    operation_type: str,
    new_text: Optional[str],
    font_size: Optional[float],
    fill_color: Optional[str],
    font_weight: Optional[str],
    italic: Optional[bool],
    alignment: Optional[str],
    line_height: Optional[float],
    bbox: Optional[BBox],
    allow_local_reflow: bool,
    allow_page_reconstruction: bool,
    scope: str = "box",
) -> Tuple[DocumentIR, Dict[str, object]]:
    page: PageIR = updated.pages[page_index]
    warnings: List[str] = []

    if operation_type == "insert_text":
        target_box = bbox or (72.0, 72.0, min(page.geometry.visual_width - 72.0, 400.0), 100.0)
        fs = font_size or 12.0
        text_val = (new_text or "New text").strip()
        is_bold = font_weight == "bold"
        max_w = max(40.0, target_box[2] - target_box[0])
        lines = wrap_text_to_width(text_val, max_w, fs, is_bold=is_bold)
        lh = line_height or fs * 1.25
        new_h = max(lh, len(lines) * lh)
        final_box: BBox = (target_box[0], target_box[1], target_box[0] + max_w, round(target_box[1] + new_h, 2))

        new_id = f"{page.id}-tb-{uuid.uuid4().hex[:8]}"
        align = alignment or "left"
        style = TextStyle(
            extracted=ExtractedTextStyle(
                font_name=_pick_standard_font_name(font_weight or "normal", italic),
                font_size=fs,
                font_weight=(font_weight or "normal"),  # type: ignore[arg-type]
                italic=bool(italic),
                fill_color=fill_color or "#000000",
            ),
            inferred=InferredTextStyle(
                font_family_fallback="Helvetica",
                alignment=align,  # type: ignore[arg-type]
                line_height=lh,
            ),
        )
        ir_lines = _build_ir_lines(lines, final_box, fs, lh, style, page)
        page.text_blocks.append(
            TextBlockElement(
                id=new_id,
                page_id=page.id,
                source_type="reconstructed",
                editability="reconstructed_editable",
                bbox=final_box,
                raw_pdf_bbox=ir_bbox_to_pdf(final_box, page.geometry),
                content="\n".join(lines),
                lines=ir_lines,
                style=style,
                confidence=ConfidenceScores(overall=1.0, text=1.0, geometry=1.0, font=1.0, reading_order=1.0),
            )
        )
        affected = [page_index]
        if final_box[3] > page.geometry.visual_height - 54.0:
            if allow_page_reconstruction:
                affected = reflow_page_blocks_and_paginate(updated, page_index, new_id, 0.1)
            else:
                raise PdfxError("LAYOUT_OVERFLOW", "Inserted text exceeds page height.", status_code=422)
        updated.document.document_version += 1
        return updated, {
            "element_id": new_id,
            "layout_strategy": "insert",
            "affected_pages": affected,
            "warnings": warnings,
        }

    block_idx = next((i for i, b in enumerate(page.text_blocks) if b.id == element_id), None)
    if block_idx is None:
        raise PdfxError("ELEMENT_NOT_FOUND", f"Text block '{element_id}' not found on page {page_index}.", status_code=404)

    block = page.text_blocks[block_idx]
    if operation_type == "delete_element":
        if block.source_type == "ocr":
            page.ocr_masked_boxes.append(block.bbox)
        page.text_blocks.pop(block_idx)
        updated.document.document_version += 1
        return updated, {
            "element_id": element_id,
            "layout_strategy": "delete",
            "affected_pages": [page_index],
            "warnings": warnings,
        }

    if operation_type in ("move_element", "resize_element"):
        if bbox is None:
            raise PdfxError("INVALID_FILE", "bbox is required for move/resize.", status_code=400)
        if block.source_type == "ocr":
            page.ocr_masked_boxes.append(block.bbox)
        fs = block.style.extracted.font_size or 12.0
        lh = block.style.inferred.line_height or fs * 1.25
        is_bold = block.style.extracted.font_weight == "bold"

        if block.container is not None and scope == "box":
            c = block.container
            if c.original_bbox is None:
                c.original_bbox = c.bbox
            raw_pad_l = max(4.0, round(block.bbox[0] - c.bbox[0], 2))
            pad_t = max(3.0, round(block.bbox[1] - c.bbox[1], 2))
            raw_pad_r = max(4.0, round(c.bbox[2] - block.bbox[2], 2))
            pad_b = max(3.0, round(c.bbox[3] - block.bbox[3], 2))
            c_align = block.style.inferred.alignment or "left"
            if c_align == "right":
                pad_r = raw_pad_r
                pad_l = min(raw_pad_l, max(8.0, raw_pad_r))
            elif c_align == "center":
                pad_l = min(raw_pad_l, 16.0)
                pad_r = min(raw_pad_r, 16.0)
            else:
                pad_l = raw_pad_l
                pad_r = min(raw_pad_r, max(8.0, raw_pad_l))
            orig_cw = max(36.0, c.bbox[2] - c.bbox[0])
            orig_ch = max(14.0, c.bbox[3] - c.bbox[1])
            new_cw = max(36.0, bbox[2] - bbox[0])
            new_ch = max(14.0, bbox[3] - bbox[1])
            dx = round(bbox[0] - c.bbox[0], 2)
            dy = round(bbox[1] - c.bbox[1], 2)

            if operation_type == "move_element" or abs(new_cw - orig_cw) <= 2.0:
                inner_h = max(12.0, block.bbox[3] - block.bbox[1])
                inner_w = max(24.0, block.bbox[2] - block.bbox[0])
                applied_ch = orig_ch if operation_type == "move_element" else max(new_ch, round(inner_h + pad_t + pad_b, 2))
                c.bbox = (round(bbox[0], 2), round(bbox[1], 2), round(bbox[0] + orig_cw, 2), round(bbox[1] + applied_ch, 2))
                final_box: BBox = (
                    round(block.bbox[0] + dx, 2),
                    round(block.bbox[1] + dy, 2),
                    round(block.bbox[0] + dx + inner_w, 2),
                    round(block.bbox[1] + dy + inner_h, 2),
                )
                for ln in block.lines:
                    ln.bbox = (round(ln.bbox[0] + dx, 2), round(ln.bbox[1] + dy, 2), round(ln.bbox[2] + dx, 2), round(ln.bbox[3] + dy, 2))
                    ln.raw_pdf_bbox = ir_bbox_to_pdf(ln.bbox, page.geometry)
                    ln.baseline_y = round(ln.baseline_y + dy, 2)
                    for sp in ln.spans:
                        sp.bbox = (round(sp.bbox[0] + dx, 2), round(sp.bbox[1] + dy, 2), round(sp.bbox[2] + dx, 2), round(sp.bbox[3] + dy, 2))
                        sp.raw_pdf_bbox = ir_bbox_to_pdf(sp.bbox, page.geometry)
                        sp.baseline_y = round(sp.baseline_y + dy, 2)
                block.bbox = final_box
                block.raw_pdf_bbox = ir_bbox_to_pdf(final_box, page.geometry)
            else:
                inner_w = max(24.0, new_cw - pad_l - pad_r)
                wrapped = wrap_text_to_width(block.content, inner_w, fs, is_bold=is_bold)
                needed_ih = max(lh, len(wrapped) * lh)
                final_box = (round(bbox[0] + pad_l, 2), round(bbox[1] + pad_t, 2), round(bbox[0] + pad_l + inner_w, 2), round(bbox[1] + pad_t + needed_ih, 2))
                final_ch = max(new_ch, round(needed_ih + pad_t + pad_b, 2))
                c.bbox = (round(bbox[0], 2), round(bbox[1], 2), round(bbox[0] + new_cw, 2), round(bbox[1] + final_ch, 2))
                block.bbox = final_box
                block.raw_pdf_bbox = ir_bbox_to_pdf(final_box, page.geometry)
                block.content = "\n".join(wrapped)
                block.lines = _build_ir_lines(wrapped, final_box, fs, lh, block.style, page)
        else:
            orig_w = max(24.0, block.bbox[2] - block.bbox[0])
            new_w = max(24.0, bbox[2] - bbox[0])
            dx = round(bbox[0] - block.bbox[0], 2)
            dy = round(bbox[1] - block.bbox[1], 2)

            if abs(new_w - orig_w) <= 2.0 and block.lines:
                # Pure move: translate all existing lines & inline spans by (dx, dy) preserving styles
                final_box = (
                    round(bbox[0], 2),
                    round(bbox[1], 2),
                    round(bbox[0] + orig_w, 2),
                    round(bbox[1] + (block.bbox[3] - block.bbox[1]), 2),
                )
                for ln in block.lines:
                    ln.bbox = (round(ln.bbox[0] + dx, 2), round(ln.bbox[1] + dy, 2), round(ln.bbox[2] + dx, 2), round(ln.bbox[3] + dy, 2))
                    ln.raw_pdf_bbox = ir_bbox_to_pdf(ln.bbox, page.geometry)
                    ln.baseline_y = round(ln.baseline_y + dy, 2)
                    for sp in ln.spans:
                        sp.bbox = (round(sp.bbox[0] + dx, 2), round(sp.bbox[1] + dy, 2), round(sp.bbox[2] + dx, 2), round(sp.bbox[3] + dy, 2))
                        sp.raw_pdf_bbox = ir_bbox_to_pdf(sp.bbox, page.geometry)
                        sp.baseline_y = round(sp.baseline_y + dy, 2)
                block.bbox = final_box
                block.raw_pdf_bbox = ir_bbox_to_pdf(final_box, page.geometry)
            else:
                wrapped = wrap_text_to_width(block.content, new_w, fs, is_bold=is_bold)
                new_h = max(bbox[3] - bbox[1], len(wrapped) * lh)
                final_box = (round(bbox[0], 2), round(bbox[1], 2), round(bbox[0] + new_w, 2), round(bbox[1] + new_h, 2))
                block.bbox = final_box
                block.raw_pdf_bbox = ir_bbox_to_pdf(final_box, page.geometry)
                block.content = "\n".join(wrapped)
                block.lines = _build_ir_lines(wrapped, final_box, fs, lh, block.style, page)

            if block.container is not None:
                c = block.container
                if c.original_bbox is None:
                    c.original_bbox = c.bbox
                # Auto-expand enclosing shade/border if moved/resized content exceeds it
                cx0 = min(c.bbox[0], round(block.bbox[0] - 8.0, 2))
                cy0 = min(c.bbox[1], round(block.bbox[1] - 6.0, 2))
                cx1 = max(c.bbox[2], round(block.bbox[2] + 8.0, 2))
                cy1 = max(c.bbox[3], round(block.bbox[3] + 6.0, 2))
                c.bbox = (cx0, cy0, cx1, cy1)

        block.source_type = "reconstructed"
        block.editability = "reconstructed_editable"
        updated.document.document_version += 1
        return updated, {
            "element_id": block.id,
            "layout_strategy": operation_type,
            "affected_pages": [page_index],
            "warnings": warnings,
        }

    # replace_text or update_text_style
    if block.source_type == "ocr":
        page.ocr_masked_boxes.append(block.bbox)
        warnings.append("Corrected OCR region will reconstruct only this bounding area over the original scan.")

    target_text = new_text if new_text is not None else block.content
    fs = font_size or block.style.extracted.font_size or 12.0
    lh = line_height or block.style.inferred.line_height or (fs * 1.25)
    weight = font_weight or block.style.extracted.font_weight or "normal"
    if weight == "unknown":
        weight = "normal"
    is_italic = italic if italic is not None else bool(block.style.extracted.italic)
    color = fill_color or block.style.extracted.fill_color or "#000000"
    align = alignment or block.style.inferred.alignment or "left"
    if align == "unknown":
        align = "left"
    is_bold = weight == "bold"

    orig_w = max(20.0, block.bbox[2] - block.bbox[0])
    orig_h = max(fs * 1.2, block.bbox[3] - block.bbox[1])
    if block.container is not None:
        raw_pad_l = max(4.0, round(block.bbox[0] - block.container.bbox[0], 2))
        c_pad_t = max(3.0, round(block.bbox[1] - block.container.bbox[1], 2))
        raw_pad_r = max(4.0, round(block.container.bbox[2] - block.bbox[2], 2))
        c_pad_b = max(3.0, round(block.container.bbox[3] - block.bbox[3], 2))
        if align == "right":
            c_pad_r = raw_pad_r
            c_pad_l = min(raw_pad_l, max(8.0, raw_pad_r))
        elif align == "center":
            c_pad_l = min(raw_pad_l, 16.0)
            c_pad_r = min(raw_pad_r, 16.0)
        else:
            c_pad_l = raw_pad_l
            c_pad_r = min(raw_pad_r, max(8.0, raw_pad_l))
        c_orig_w = block.container.bbox[2] - block.container.bbox[0]
        c_orig_h = block.container.bbox[3] - block.container.bbox[1]
    else:
        c_pad_l, c_pad_t, c_pad_r, c_pad_b = 8.0, 6.0, 8.0, 6.0
        c_orig_w, c_orig_h = orig_w, orig_h
    single_line_w = estimate_text_width_pt(target_text.replace("\n", " "), fs, is_bold=is_bold)

    style_overridden = any(x is not None for x in (font_size, fill_color, font_weight, italic, alignment, line_height))
    orig_lines = block.lines
    raw_input_lines = target_text.split("\n")

    strategy = "local_reflow"
    preserved_ir_lines: Optional[List[TextLine]] = None
    handled = False

    if (
        operation_type == "replace_text"
        and block.editability == "native_editable"
        and "\n" not in target_text
        and single_line_w <= orig_w * 1.15
        and not style_overridden
    ):
        strategy = "native_in_place"
        wrapped = [target_text]
        new_box = (block.bbox[0], block.bbox[1], round(max(block.bbox[2], block.bbox[0] + single_line_w), 2), block.bbox[3])
        handled = True
    elif (
        operation_type == "replace_text"
        and not style_overridden
        and len(orig_lines) > 1
        and len(raw_input_lines) == len(orig_lines)
    ):
        # Line-preserving edit: keep untouched lines & inline prefix spans (e.g. bold 'P ' + gray number) intact
        strategy = "local_reflow"
        wrapped = []
        preserved_ir_lines = []
        avail_w = max(orig_w, page.geometry.visual_width - block.bbox[0] - 36.0)
        max_line_w = orig_w
        for idx, new_ltxt in enumerate(raw_input_lines):
            orig_ln = orig_lines[idx]
            if new_ltxt.strip() == orig_ln.text.strip():
                preserved_ir_lines.append(orig_ln.model_copy(deep=True))
                wrapped.append(orig_ln.text)
                max_line_w = max(max_line_w, orig_ln.bbox[2] - orig_ln.bbox[0])
                continue
            # Modified line: preserve leading prefix span (like 'P' or 'E ') if intact
            new_spans: List[TextSpan] = []
            if len(orig_ln.spans) >= 2 and new_ltxt.startswith(orig_ln.spans[0].text):
                prefix_sp = orig_ln.spans[0].model_copy(deep=True)
                rest_txt = new_ltxt[len(prefix_sp.text):]
                rest_template = orig_ln.spans[1].model_copy(deep=True)
                rest_template.id = uuid.uuid4().hex
                rest_template.text = rest_txt
                pw_sp = estimate_text_width_pt(
                    prefix_sp.text,
                    prefix_sp.style.extracted.font_size or fs,
                    is_bold=(prefix_sp.style.extracted.font_weight == "bold"),
                )
                rw_sp = estimate_text_width_pt(
                    rest_txt,
                    rest_template.style.extracted.font_size or fs,
                    is_bold=(rest_template.style.extracted.font_weight == "bold"),
                )
                prefix_sp.bbox = (orig_ln.bbox[0], orig_ln.bbox[1], round(orig_ln.bbox[0] + pw_sp, 2), orig_ln.bbox[3])
                prefix_sp.raw_pdf_bbox = ir_bbox_to_pdf(prefix_sp.bbox, page.geometry)
                rest_template.bbox = (prefix_sp.bbox[2], orig_ln.bbox[1], round(prefix_sp.bbox[2] + rw_sp, 2), orig_ln.bbox[3])
                rest_template.raw_pdf_bbox = ir_bbox_to_pdf(rest_template.bbox, page.geometry)
                new_spans = [prefix_sp, rest_template]
                line_w_est = pw_sp + rw_sp
            else:
                dom_sp = max(orig_ln.spans, key=lambda s: len(s.text)) if orig_ln.spans else None
                sp_style = dom_sp.style.model_copy(deep=True) if dom_sp else block.style.model_copy(deep=True)
                line_w_est = estimate_text_width_pt(
                    new_ltxt,
                    sp_style.extracted.font_size or fs,
                    is_bold=(sp_style.extracted.font_weight == "bold"),
                )
                lbox_sp: BBox = (orig_ln.bbox[0], orig_ln.bbox[1], round(orig_ln.bbox[0] + line_w_est, 2), orig_ln.bbox[3])
                new_spans = [
                    TextSpan(
                        id=uuid.uuid4().hex,
                        text=new_ltxt,
                        bbox=lbox_sp,
                        raw_pdf_bbox=ir_bbox_to_pdf(lbox_sp, page.geometry),
                        baseline_y=orig_ln.baseline_y,
                        style=sp_style,
                    )
                ]
            if line_w_est > avail_w:
                preserved_ir_lines = None
                break
            max_line_w = max(max_line_w, line_w_est)
            lbox_new: BBox = (orig_ln.bbox[0], orig_ln.bbox[1], round(orig_ln.bbox[0] + line_w_est, 2), orig_ln.bbox[3])
            preserved_ir_lines.append(
                TextLine(
                    id=orig_ln.id,
                    text=new_ltxt,
                    bbox=lbox_new,
                    raw_pdf_bbox=ir_bbox_to_pdf(lbox_new, page.geometry),
                    baseline_y=orig_ln.baseline_y,
                    spans=new_spans,
                )
            )
            wrapped.append(new_ltxt)
        if preserved_ir_lines is not None:
            new_box = (
                block.bbox[0],
                block.bbox[1],
                round(min(page.geometry.visual_width - 18.0, block.bbox[0] + max_line_w), 2),
                block.bbox[3],
            )
            handled = True

    if not handled:
        strategy = "local_reflow"
        if block.container is not None:
            inner_avail_w = max(orig_w, c_orig_w - c_pad_l - c_pad_r)
            wrap_w = inner_avail_w
        else:
            avail_w = max(orig_w, page.geometry.visual_width - 36.0)
            wrap_w = orig_w if len(block.lines) > 1 or "\n" in target_text else min(avail_w, max(orig_w, single_line_w))
        wrapped = wrap_text_to_width(target_text, wrap_w, fs, is_bold=is_bold)
        if len(wrapped) == max(1, len(block.lines)) and not style_overridden:
            new_y1 = block.bbox[3]
        elif len(wrapped) < len(block.lines):
            needed_h = max(fs * 1.2, len(wrapped) * lh)
            new_y1 = round(block.bbox[1] + needed_h, 2)
        else:
            needed_h = max(orig_h, len(wrapped) * lh)
            new_y1 = round(block.bbox[1] + needed_h, 2)

        if align == "center" and len(wrapped) == 1:
            old_mid = (block.bbox[0] + block.bbox[2]) / 2.0
            half = max(orig_w, wrap_w) / 2.0
            new_x0 = round(max(18.0, old_mid - half), 2)
            new_x1 = round(min(page.geometry.visual_width - 18.0, old_mid + half), 2)
        else:
            new_x0 = block.bbox[0]
            if block.container is not None:
                longest_line_w = max(
                    (estimate_text_width_pt(ln, fs, is_bold=is_bold) for ln in wrapped),
                    default=orig_w,
                )
                content_w = min(wrap_w, max(20.0, longest_line_w)) if len(wrapped) == 1 else wrap_w
                if len(wrapped) == 1 and longest_line_w > wrap_w:
                    content_w = longest_line_w
                new_x1 = round(max(new_x0 + 10.0, min(page.geometry.visual_width - 18.0, new_x0 + content_w)), 2)
            else:
                new_x1 = round(max(new_x0 + 10.0, min(page.geometry.visual_width - 18.0, new_x0 + wrap_w)), 2)

        if not allow_local_reflow and len(wrapped) > max(1, len(block.lines)):
            raise PdfxError(
                "LAYOUT_OVERFLOW",
                "Replacement text wraps onto more lines and local reflow is disabled.",
                status_code=422,
            )
        new_box = (new_x0, block.bbox[1], new_x1, new_y1)
        if block.style.extracted.is_subset:
            fallback_family = _pick_standard_font_name(weight, is_italic, block.style.extracted.font_name)
            warnings.append(
                f"Font '{block.style.extracted.font_name}' is subsetted; reconstructed using {fallback_family}."
            )

    new_style = TextStyle(
        extracted=ExtractedTextStyle(
            font_resource=block.style.extracted.font_resource,
            font_name=block.style.extracted.font_name or _pick_standard_font_name(weight, is_italic),
            is_embedded=block.style.extracted.is_embedded,
            is_subset=block.style.extracted.is_subset,
            encoding=block.style.extracted.encoding,
            font_size=fs,
            font_weight=weight,  # type: ignore[arg-type]
            italic=is_italic,
            fill_color=color,
        ),
        inferred=InferredTextStyle(
            font_family_fallback="Helvetica",
            alignment=align,  # type: ignore[arg-type]
            line_height=lh,
        ),
    )

    delta_y = round(new_box[3] - block.bbox[3], 2)
    block.content = "\n".join(wrapped)
    block.bbox = new_box
    block.raw_pdf_bbox = ir_bbox_to_pdf(new_box, page.geometry)
    block.lines = preserved_ir_lines if preserved_ir_lines is not None else _build_ir_lines(wrapped, new_box, fs, lh, new_style, page)
    block.style = new_style
    block.warnings = warnings
    if block.container is not None:
        c = block.container
        nx0_c = c.bbox[0]
        ny0_c = c.bbox[1]
        c_base_w = (c.original_bbox[2] - c.original_bbox[0]) if c.original_bbox else c_orig_w
        c_base_h = (c.original_bbox[3] - c.original_bbox[1]) if c.original_bbox else c_orig_h
        nx1_c = max(round(nx0_c + c_base_w, 2), round(new_box[2] + c_pad_r, 2))
        ny1_c = max(round(ny0_c + c_base_h, 2), round(new_box[3] + c_pad_b, 2))
        grown_c_bbox: BBox = (nx0_c, ny0_c, nx1_c, ny1_c)
        if grown_c_bbox != c.bbox:
            if c.original_bbox is None:
                c.original_bbox = c.bbox
            c.bbox = grown_c_bbox
            strategy = "local_reflow"
            delta_y = round(grown_c_bbox[3] - (ny0_c + c_orig_h), 2)
    if strategy != "native_in_place":
        block.source_type = "reconstructed"
        block.editability = "reconstructed_editable"

    affected_pages = [page_index]
    if (
        allow_local_reflow
        and block.layout_policy == "flow"
        and block.role == "body"
        and (abs(delta_y) > 2.0 or new_box[3] > page.geometry.visual_height - 54.0)
    ):
        if allow_page_reconstruction:
            affected_pages = reflow_page_blocks_and_paginate(updated, page_index, block.id, delta_y)
            if len(affected_pages) > 1:
                strategy = "page_pagination"
        elif new_box[3] > page.geometry.visual_height - 54.0:
            raise PdfxError(
                "LAYOUT_OVERFLOW",
                "Replacement text overflows page height and pagination is disabled.",
                status_code=422,
            )

    updated.document.document_version += 1
    return updated, {
        "element_id": block.id,
        "layout_strategy": strategy,
        "affected_pages": affected_pages,
        "warnings": warnings,
    }


def _build_ir_lines(
    lines: List[str],
    box: BBox,
    fs: float,
    lh: float,
    style: TextStyle,
    page: PageIR,
) -> List[TextLine]:
    ir_lines: List[TextLine] = []
    for i, ltxt in enumerate(lines):
        ly0 = round(box[1] + i * lh, 2)
        ly1 = round(ly0 + fs, 2)
        lbox: BBox = (box[0], ly0, box[2], ly1)
        ir_lines.append(
            TextLine(
                id=uuid.uuid4().hex,
                text=ltxt,
                bbox=lbox,
                raw_pdf_bbox=ir_bbox_to_pdf(lbox, page.geometry),
                baseline_y=ly1,
                spans=[
                    TextSpan(
                        id=uuid.uuid4().hex,
                        text=ltxt,
                        bbox=lbox,
                        raw_pdf_bbox=ir_bbox_to_pdf(lbox, page.geometry),
                        baseline_y=ly1,
                        style=style,
                    )
                ],
            )
        )
    return ir_lines


def _draw_table_pdf_ops(
    pdf: pikepdf.Pdf,
    pike_page: pikepdf.Page,
    page_ir: PageIR,
    tbl: TableElement,
) -> bytes:
    """Render structured table grid, header fills, and cell text in PDF user space."""
    font_res = _ensure_font_resource(pdf, pike_page, "Helvetica")
    bold_res = _ensure_font_resource(pdf, pike_page, "Helvetica-Bold")
    br, bg, bb = _hex_to_rgb_floats(tbl.border_color)
    out = bytearray()
    for cell in tbl.cells:
        pdf_box = ir_bbox_to_pdf(cell.bbox, page_ir.geometry)
        px0, py0, px1, py1 = pdf_box
        pw = px1 - px0
        ph = py1 - py0
        if cell.fill_color:
            fr, fg, fb = _hex_to_rgb_floats(cell.fill_color)
            out.extend(f"\nq {fr} {fg} {fb} rg {px0:.2f} {py0:.2f} {pw:.2f} {ph:.2f} re f Q\n".encode("latin-1"))
        out.extend(f"\nq 0.6 w {br} {bg} {bb} RG {px0:.2f} {py0:.2f} {pw:.2f} {ph:.2f} re S Q\n".encode("latin-1"))
        if cell.text:
            use_font = bold_res if (tbl.has_header_row and cell.row_index == 0) else font_res
            fs = cell.font_size or 9.0
            wrapped = wrap_text_to_width(cell.text, max(10.0, pw - 8.0), fs, is_bold=(use_font == bold_res))
            for li, line in enumerate(wrapped):
                ty = py1 - (fs + 3.0) - li * (fs * 1.22)
                if ty < py0 + 2.0:
                    break
                tx = px0 + 4.0
                out.extend(
                    _encode_pdf_bytes(
                        f"\nq 0 0 0 rg BT /{use_font} {fs:.2f} Tf 1 0 0 1 {tx:.2f} {ty:.2f} Tm ({_escape_pdf_text(line)}) Tj ET Q\n"
                    )
                )
    return bytes(out)


def export_pdf_from_ir(
    original_pdf_path: Path,
    original_ir: DocumentIR,
    working_ir: DocumentIR,
    output_pdf_path: Path,
    password: Optional[str] = None,
) -> Dict[str, object]:
    """Generate a new validated PDF applying text, OCR region, table, image, and page-tree diffs."""
    tmp_path = output_pdf_path.with_name(f".{output_pdf_path.stem}.{uuid.uuid4().hex[:6]}.tmp.pdf")
    output_pdf_path.parent.mkdir(parents=True, exist_ok=True)

    with pikepdf.open(original_pdf_path, password=password or "") as orig_pdf:
        out_pdf = pikepdf.Pdf.new()
        # Preserve document outlines/bookmarks when possible
        if "/Outlines" in orig_pdf.Root:
            try:
                out_pdf.Root["/Outlines"] = out_pdf.copy_foreign(orig_pdf.Root["/Outlines"])
            except Exception:  # noqa: BLE001
                pass

        orig_pages_by_idx = {p.index: p for p in original_ir.pages}

        for work_page_ir in working_ir.pages:
            if not work_page_ir.is_generated and work_page_ir.source_page_index is not None:
                src_idx = work_page_ir.source_page_index
                out_pdf.pages.append(orig_pdf.pages[src_idx])
                pike_page = out_pdf.pages[-1]
                orig_page_ir = orig_pages_by_idx.get(src_idx)
            else:
                g = work_page_ir.geometry
                mw = abs(g.media_box[2] - g.media_box[0])
                mh = abs(g.media_box[3] - g.media_box[1])
                pike_page = out_pdf.add_blank_page(page_size=(mw, mh))
                if g.crop_box != g.media_box:
                    pike_page.CropBox = list(g.crop_box)
                if g.rotation:
                    pike_page.Rotate = g.rotation
                orig_page_ir = None

            orig_by_id = {b.id: b for b in orig_page_ir.text_blocks} if orig_page_ir else {}
            work_by_id = {b.id: b for b in work_page_ir.text_blocks}

            deleted_or_reconstructed: List[TextBlockElement] = []
            native_replacements: Dict[int, str] = {}
            added_or_reconstructed: List[TextBlockElement] = []

            for bid, orig_b in orig_by_id.items():
                work_b = work_by_id.get(bid)
                if work_b is None:
                    deleted_or_reconstructed.append(orig_b)
                elif (
                    work_b.content != orig_b.content
                    or work_b.bbox != orig_b.bbox
                    or work_b.style != orig_b.style
                    or work_b.container != orig_b.container
                ):
                    if (
                        orig_b.editability == "native_editable"
                        and work_b.source_type == "native_pdf"
                        and work_b.container == orig_b.container
                        and orig_b.source_mapping.operator_range is not None
                        and "\n" not in work_b.content
                    ):
                        native_replacements[orig_b.source_mapping.operator_range[0]] = work_b.content
                    else:
                        deleted_or_reconstructed.append(orig_b)
                        added_or_reconstructed.append(work_b)

            for bid, work_b in work_by_id.items():
                if bid not in orig_by_id and work_b.source_type != "ocr":
                    added_or_reconstructed.append(work_b)

            # Diff tables
            orig_tbls = {t.id: t for t in orig_page_ir.tables} if orig_page_ir else {}
            modified_tables: List[TableElement] = []
            removed_table_texts: List[str] = []
            removed_table_boxes: List[BBox] = []
            for tid, orig_t in orig_tbls.items():
                wt = next((t for t in work_page_ir.tables if t.id == tid), None)
                if wt is None or wt != orig_t:
                    removed_table_texts.extend(c.text.strip() for c in orig_t.cells if c.text.strip())
                    removed_table_boxes.append(ir_bbox_to_pdf(orig_t.original_bbox or orig_t.bbox, work_page_ir.geometry))
                if wt is not None and wt != orig_t:
                    modified_tables.append(wt)
            for wt in work_page_ir.tables:
                if wt.id not in orig_tbls:
                    modified_tables.append(wt)

            # Diff images
            orig_imgs = {im.id: im for im in orig_page_ir.images} if orig_page_ir else {}
            work_imgs = {im.id: im for im in work_page_ir.images}
            removed_xobj_names = set()
            imgs_to_draw: List[ImageElement] = []
            for iid, oim in orig_imgs.items():
                wim = work_imgs.get(iid)
                if wim is None or wim != oim:
                    if oim.object_name:
                        removed_xobj_names.add(oim.object_name.lstrip("/"))
                if wim is not None and wim != oim:
                    imgs_to_draw.append(wim)
            for iid, wim in work_imgs.items():
                if iid not in orig_imgs:
                    imgs_to_draw.append(wim)

            has_changes = bool(
                deleted_or_reconstructed
                or native_replacements
                or added_or_reconstructed
                or modified_tables
                or removed_table_texts
                or removed_xobj_names
                or imgs_to_draw
                or work_page_ir.ocr_masked_boxes
            )
            if not has_changes:
                continue

            instructions = list(pikepdf.parse_content_stream(pike_page)) if "/Contents" in pike_page else []
            op_positions = _track_text_operator_positions(instructions) if instructions else {}
            texts_to_remove = set(removed_table_texts)
            removed_container_pdf_boxes: List[BBox] = []
            op_indices_to_remove = set()
            removal_boxes: List[BBox] = list(removed_table_boxes)
            for rb in deleted_or_reconstructed:
                removal_boxes.append(rb.raw_pdf_bbox)
                wb_match = work_by_id.get(rb.id)
                if rb.container is not None and (wb_match is None or wb_match.container != rb.container):
                    orig_cbox = rb.container.original_bbox or rb.container.bbox
                    removed_container_pdf_boxes.append(ir_bbox_to_pdf(orig_cbox, work_page_ir.geometry))
                if rb.source_mapping.operator_range is not None:
                    start, end = rb.source_mapping.operator_range
                    for oi in range(start, end + 1):
                        op_indices_to_remove.add(oi)
                for line in rb.lines:
                    if line.text.strip():
                        texts_to_remove.add(line.text.strip())
            if removed_container_pdf_boxes and instructions:
                op_indices_to_remove |= _track_shape_ops_to_remove(instructions, removed_container_pdf_boxes)

            new_instructions = []
            for idx, (operands, operator) in enumerate(instructions):
                op = str(operator)
                if idx in native_replacements and op == "Tj":
                    new_instructions.append(([pikepdf.String(_normalize_for_pdf(native_replacements[idx]))], operator))
                    continue
                if idx in op_indices_to_remove:
                    continue
                if op == "Do" and len(operands) == 1 and str(operands[0]).lstrip("/") in removed_xobj_names:
                    continue
                if op in ("Tj", "TJ") and idx in op_positions and removal_boxes:
                    px, py = op_positions[idx]
                    if any(
                        (bx0 - 6.0) <= px <= (bx1 + 6.0) and (by0 - 6.0) <= py <= (by1 + 14.0)
                        for bx0, by0, bx1, by1 in removal_boxes
                    ):
                        continue
                if op == "Tj" and len(operands) == 1 and idx not in op_positions:
                    s = str(operands[0]).strip()
                    if s and s in texts_to_remove:
                        continue
                elif op == "TJ" and len(operands) == 1 and idx not in op_positions:
                    joined = "".join(str(x) for x in operands[0] if isinstance(x, pikepdf.String)).strip()
                    if joined and joined in texts_to_remove:
                        continue
                new_instructions.append((operands, operator))

            extra_bytes = bytearray()

            # Region-level scan clean patch only for explicitly edited/deleted OCR regions
            for mbox in work_page_ir.ocr_masked_boxes:
                px0, py0, px1, py1 = ir_bbox_to_pdf(mbox, work_page_ir.geometry)
                extra_bytes.extend(
                    f"\nq 1 1 1 rg {px0 - 1:.2f} {py0 - 1:.2f} {px1 - px0 + 2:.2f} {py1 - py0 + 2:.2f} re f Q\n".encode("latin-1")
                )

            # Clear old bordered table area cleanly if modifying an existing table
            for mt in modified_tables:
                if mt.original_bbox is not None:
                    px0, py0, px1, py1 = ir_bbox_to_pdf(mt.original_bbox, work_page_ir.geometry)
                    extra_bytes.extend(
                        f"\nq 1 1 1 rg {px0 - 1:.2f} {py0 - 1:.2f} {px1 - px0 + 2:.2f} {py1 - py0 + 2:.2f} re f Q\n".encode("latin-1")
                    )
                extra_bytes.extend(_draw_table_pdf_ops(out_pdf, pike_page, work_page_ir, mt))

            # Draw new/replaced/moved/resized images
            for im_el in imgs_to_draw:
                if im_el.asset_path and Path(im_el.asset_path).exists():
                    xobj_name = _embed_image_xobject(out_pdf, pike_page, Path(im_el.asset_path), im_el.crop_norm)
                    px0, py0, px1, py1 = ir_bbox_to_pdf(im_el.bbox, work_page_ir.geometry)
                    pw = max(1.0, px1 - px0)
                    ph = max(1.0, py1 - py0)
                    extra_bytes.extend(
                        f"\nq {pw:.2f} 0 0 {ph:.2f} {px0:.2f} {py0:.2f} cm /{xobj_name} Do Q\n".encode("latin-1")
                    )
                elif im_el.object_name:
                    # Reposition/resize existing page XObject without re-encoding
                    px0, py0, px1, py1 = ir_bbox_to_pdf(im_el.bbox, work_page_ir.geometry)
                    pw = max(1.0, px1 - px0)
                    ph = max(1.0, py1 - py0)
                    raw_name = im_el.object_name.lstrip("/")
                    extra_bytes.extend(
                        f"\nq {pw:.2f} 0 0 {ph:.2f} {px0:.2f} {py0:.2f} cm /{raw_name} Do Q\n".encode("latin-1")
                    )

            # Draw added / reconstructed text blocks with optional container box + per-span typography
            for ab in added_or_reconstructed:
                if ab.container is not None:
                    orig_ab = orig_by_id.get(ab.id)
                    need_draw_container = orig_ab is None or orig_ab.container != ab.container
                    if need_draw_container:
                        cpx0, cpy0, cpx1, cpy1 = ir_bbox_to_pdf(ab.container.bbox, work_page_ir.geometry)
                        cpw = max(1.0, cpx1 - cpx0)
                        cph = max(1.0, cpy1 - cpy0)
                        if ab.container.fill_color:
                            fr, fg, fb = _hex_to_rgb_floats(ab.container.fill_color)
                            extra_bytes.extend(
                                f"\nq {fr} {fg} {fb} rg {cpx0:.2f} {cpy0:.2f} {cpw:.2f} {cph:.2f} re f Q\n".encode("latin-1")
                            )
                        if ab.container.stroke_color and ab.container.stroke_width > 0:
                            sr, sg, sb = _hex_to_rgb_floats(ab.container.stroke_color)
                            sw = ab.container.stroke_width
                            extra_bytes.extend(
                                f"\nq {sw:.2f} w {sr} {sg} {sb} RG {cpx0:.2f} {cpy0:.2f} {cpw:.2f} {cph:.2f} re S Q\n".encode("latin-1")
                            )
                align = ab.style.inferred.alignment
                box_w = ab.bbox[2] - ab.bbox[0]
                for line in ab.lines:
                    spans = line.spans or []
                    if not spans:
                        continue
                    pdf_x0, pdf_y0, _, _ = line.raw_pdf_bbox
                    if align in ("center", "right"):
                        total_lw = sum(
                            estimate_text_width_pt(
                                sp.text,
                                sp.style.extracted.font_size or 12.0,
                                is_bold=(sp.style.extracted.font_weight == "bold"),
                            )
                            for sp in spans
                        )
                        if align == "center":
                            pdf_x0 += max(0.0, (box_w - total_lw) / 2.0)
                        else:
                            pdf_x0 += max(0.0, box_w - total_lw)
                    x_cursor = pdf_x0
                    for sp in spans:
                        sp_w_str = sp.style.extracted.font_weight
                        if sp_w_str == "unknown":
                            sp_w_str = "normal"
                        sp_font = _pick_standard_font_name(
                            sp_w_str,
                            sp.style.extracted.italic,
                            sp.style.extracted.font_name,
                        )
                        font_res = _ensure_font_resource(out_pdf, pike_page, sp_font)
                        fs = sp.style.extracted.font_size or ab.style.extracted.font_size or 12.0
                        r, g, b = _hex_to_rgb_floats(sp.style.extracted.fill_color)
                        baseline_pdf_y = pdf_y0 + fs * 0.2
                        safe_txt = _escape_pdf_text(sp.text)
                        extra_bytes.extend(
                            _encode_pdf_bytes(
                                f"\nq {r} {g} {b} rg BT /{font_res} {fs:.2f} Tf 1 0 0 1 {x_cursor:.2f} {baseline_pdf_y:.2f} Tm ({safe_txt}) Tj ET Q\n"
                            )
                        )
                        x_cursor += estimate_text_width_pt(sp.text, fs, is_bold=(sp_w_str == "bold"))

            base_bytes = pikepdf.unparse_content_stream(new_instructions) if new_instructions else b""
            pike_page.Contents = out_pdf.make_stream(base_bytes + bytes(extra_bytes))

        out_pdf.save(tmp_path)

    validator = PyPdfiumValidator()
    val = validator.validate(tmp_path, expected_page_count=len(working_ir.pages))
    if not val.valid:
        tmp_path.unlink(missing_ok=True)
        raise PdfxError(
            "EXPORT_VALIDATION_FAILED",
            "Exported PDF failed independent PDFium validation.",
            status_code=500,
            details={"errors": val.errors},
        )

    with pdfplumber.open(tmp_path) as plumber_doc:
        if len(plumber_doc.pages) != len(working_ir.pages):
            tmp_path.unlink(missing_ok=True)
            raise PdfxError("EXPORT_VALIDATION_FAILED", "Page count mismatch on export reopen.", status_code=500)

    tmp_path.replace(output_pdf_path)
    return {
        "valid": True,
        "page_count": val.page_count,
        "warnings": [],
    }
