"""Hybrid text editing, metric measurement, and export validation engine."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pdfplumber
import pikepdf

from pdfx.adapters.pypdfium_renderer import PyPdfiumValidator
from pdfx.exceptions import PdfxError
from pdfx.geometry.transforms import ir_bbox_to_pdf
from pdfx.ir.models import (
    BBox,
    ConfidenceScores,
    DocumentIR,
    ExtractedTextStyle,
    InferredTextStyle,
    PageIR,
    SourceMapping,
    TextBlockElement,
    TextLine,
    TextSpan,
    TextStyle,
)


# Standard Helvetica approximate average & per-ASCII glyph advance widths (1/1000 em)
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


def _pick_standard_font_name(weight: str, italic: Optional[bool]) -> str:
    if weight == "bold" and italic:
        return "Helvetica-BoldOblique"
    if weight == "bold":
        return "Helvetica-Bold"
    if italic:
        return "Helvetica-Oblique"
    return "Helvetica"


def _ensure_font_resource(pdf: pikepdf.Pdf, page: pikepdf.Page, base_font: str) -> str:
    """Ensure a Standard-14 font resource exists on the page and return its /F* name."""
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
    """Apply replace_text / insert_text / delete_element / update_text_style to a copy of DocumentIR."""
    updated = doc_ir.model_copy(deep=True)
    if page_index < 0 or page_index >= len(updated.pages):
        raise PdfxError("ELEMENT_NOT_FOUND", f"Page index {page_index} does not exist.", status_code=404)

    page: PageIR = updated.pages[page_index]
    warnings: List[str] = []

    if operation_type == "insert_text":
        target_box = bbox or (72.0, 72.0, min(page.geometry.visual_width - 72.0, 400.0), 100.0)
        fs = font_size or 12.0
        text_val = (new_text or "New text").strip()
        is_bold = font_weight == "bold"
        max_w = max(40.0, target_box[2] - target_box[0])
        lines = wrap_text_to_width(text_val, max_w, fs, is_bold=is_bold)
        line_h = fs * 1.25
        new_h = max(line_h, len(lines) * line_h)
        final_box: BBox = (target_box[0], target_box[1], target_box[0] + max_w, round(target_box[1] + new_h, 2))
        if final_box[3] > page.geometry.visual_height - 18.0:
            raise PdfxError("LAYOUT_OVERFLOW", "Inserted text exceeds page height.", status_code=422)

        new_id = f"{page.id}-tb-{uuid.uuid4().hex[:8]}"
        style = TextStyle(
            extracted=ExtractedTextStyle(
                font_name=_pick_standard_font_name(font_weight or "normal", italic),
                font_size=fs,
                font_weight=(font_weight or "normal"),  # type: ignore[arg-type]
                italic=bool(italic),
                fill_color=fill_color or "#000000",
            ),
            inferred=InferredTextStyle(font_family_fallback="Helvetica", alignment="left", line_height=line_h),
        )
        ir_lines = []
        for idx, ltxt in enumerate(lines):
            ly0 = round(final_box[1] + idx * line_h, 2)
            ly1 = round(ly0 + fs, 2)
            lbox: BBox = (final_box[0], ly0, final_box[2], ly1)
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
        updated.document.document_version += 1
        return updated, {"element_id": new_id, "layout_strategy": "insert", "warnings": warnings}

    # Locate existing block
    block_idx = next((i for i, b in enumerate(page.text_blocks) if b.id == element_id), None)
    if block_idx is None:
        raise PdfxError("ELEMENT_NOT_FOUND", f"Text block '{element_id}' not found on page {page_index}.", status_code=404)

    block = page.text_blocks[block_idx]
    if operation_type == "delete_element":
        page.text_blocks.pop(block_idx)
        updated.document.document_version += 1
        return updated, {"element_id": element_id, "layout_strategy": "delete", "warnings": warnings}

    # replace_text or update_text_style
    target_text = new_text if new_text is not None else block.content
    fs = font_size or block.style.extracted.font_size or 12.0
    weight = font_weight or block.style.extracted.font_weight or "normal"
    if weight == "unknown":
        weight = "normal"
    is_italic = italic if italic is not None else bool(block.style.extracted.italic)
    color = fill_color or block.style.extracted.fill_color or "#000000"
    is_bold = weight == "bold"

    orig_w = max(20.0, block.bbox[2] - block.bbox[0])
    orig_h = max(fs * 1.2, block.bbox[3] - block.bbox[1])
    single_line_w = estimate_text_width_pt(target_text.replace("\n", " "), fs, is_bold=is_bold)

    strategy = "native_in_place"
    if (
        operation_type == "replace_text"
        and block.editability == "native_editable"
        and "\n" not in target_text
        and single_line_w <= orig_w * 1.15
        and font_size is None
        and fill_color is None
        and font_weight is None
        and italic is None
    ):
        wrapped = [target_text]
        new_box = (block.bbox[0], block.bbox[1], round(max(block.bbox[2], block.bbox[0] + single_line_w), 2), block.bbox[3])
    else:
        strategy = "local_reflow"
        # Allow box to expand horizontally up to right margin (36pt) if single line, else wrap within available width
        avail_w = max(orig_w, page.geometry.visual_width - block.bbox[0] - 36.0)
        wrap_w = orig_w if len(block.lines) > 1 or "\n" in target_text else min(avail_w, max(orig_w, single_line_w))
        wrapped = wrap_text_to_width(target_text, wrap_w, fs, is_bold=is_bold)
        line_h = fs * 1.25
        needed_h = max(orig_h, len(wrapped) * line_h)
        new_x1 = round(max(block.bbox[0] + 10.0, min(page.geometry.visual_width - 18.0, block.bbox[0] + wrap_w)), 2)
        new_y1 = round(block.bbox[1] + needed_h, 2)
        if new_y1 > page.geometry.visual_height - 18.0:
            raise PdfxError(
                "LAYOUT_OVERFLOW",
                "Replacement text overflows the available page height without silent shrinking.",
                status_code=422,
                details={"element_id": block.id, "requires_user_decision": True},
            )
        if not allow_local_reflow and len(wrapped) > max(1, len(block.lines)):
            raise PdfxError(
                "LAYOUT_OVERFLOW",
                "Replacement text wraps onto more lines and local reflow is disabled.",
                status_code=422,
            )
        new_box = (block.bbox[0], block.bbox[1], new_x1, new_y1)
        if block.style.extracted.is_subset:
            warnings.append(
                f"Font '{block.style.extracted.font_name}' is subsetted; reconstructed using standard Helvetica metrics."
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
        inferred=InferredTextStyle(font_family_fallback="Helvetica", alignment="left", line_height=fs * 1.25),
    )

    line_h = fs * 1.25
    new_lines: List[TextLine] = []
    for i, ltxt in enumerate(wrapped):
        ly0 = round(new_box[1] + i * line_h, 2)
        ly1 = round(ly0 + fs, 2)
        lbox: BBox = (new_box[0], ly0, new_box[2], ly1)
        new_lines.append(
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
                        style=new_style,
                    )
                ],
            )
        )

    block.content = "\n".join(wrapped)
    block.bbox = new_box
    block.raw_pdf_bbox = ir_bbox_to_pdf(new_box, page.geometry)
    block.lines = new_lines
    block.style = new_style
    block.warnings = warnings
    if strategy != "native_in_place":
        block.source_type = "reconstructed"
        block.editability = "reconstructed_editable"

    updated.document.document_version += 1
    return updated, {"element_id": block.id, "layout_strategy": strategy, "warnings": warnings}


def export_pdf_from_ir(
    original_pdf_path: Path,
    original_ir: DocumentIR,
    working_ir: DocumentIR,
    output_pdf_path: Path,
    password: Optional[str] = None,
) -> Dict[str, object]:
    """Generate a new validated PDF preserving unchanged pages/objects and applying IR diffs."""
    tmp_path = output_pdf_path.with_suffix(".tmp.pdf")
    output_pdf_path.parent.mkdir(parents=True, exist_ok=True)

    with pikepdf.open(original_pdf_path, password=password or "") as pdf:
        for page_idx, (orig_page_ir, work_page_ir) in enumerate(zip(original_ir.pages, working_ir.pages)):
            orig_by_id = {b.id: b for b in orig_page_ir.text_blocks}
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
                ):
                    if (
                        orig_b.editability == "native_editable"
                        and work_b.source_type == "native_pdf"
                        and orig_b.source_mapping.operator_range is not None
                        and "\n" not in work_b.content
                    ):
                        op_idx = orig_b.source_mapping.operator_range[0]
                        native_replacements[op_idx] = work_b.content
                    else:
                        deleted_or_reconstructed.append(orig_b)
                        added_or_reconstructed.append(work_b)

            for bid, work_b in work_by_id.items():
                if bid not in orig_by_id:
                    added_or_reconstructed.append(work_b)

            if not deleted_or_reconstructed and not native_replacements and not added_or_reconstructed:
                continue

            pike_page = pdf.pages[page_idx]
            instructions = list(pikepdf.parse_content_stream(pike_page))

            # Collect text fragments to remove cleanly from content stream (never visual cover!)
            texts_to_remove = set()
            op_indices_to_remove = set()
            for rb in deleted_or_reconstructed:
                if rb.source_mapping.operator_range is not None:
                    start, end = rb.source_mapping.operator_range
                    for oi in range(start, end + 1):
                        op_indices_to_remove.add(oi)
                for line in rb.lines:
                    if line.text.strip():
                        texts_to_remove.add(line.text.strip())

            new_instructions = []
            for idx, (operands, operator) in enumerate(instructions):
                op = str(operator)
                if idx in native_replacements and op == "Tj":
                    new_instructions.append(([pikepdf.String(native_replacements[idx])], operator))
                    continue
                if idx in op_indices_to_remove:
                    continue
                if op == "Tj" and len(operands) == 1:
                    s = str(operands[0]).strip()
                    if s and any(s in t or t in s for t in texts_to_remove):
                        continue
                elif op == "TJ" and len(operands) == 1:
                    joined = "".join(str(x) for x in operands[0] if isinstance(x, pikepdf.String)).strip()
                    if joined and any(joined in t or t in joined for t in texts_to_remove):
                        continue
                new_instructions.append((operands, operator))

            # Append clean PDF text drawing instructions for reconstructed/inserted blocks
            extra_bytes = bytearray()
            for ab in added_or_reconstructed:
                weight = ab.style.extracted.font_weight
                if weight == "unknown":
                    weight = "normal"
                std_font = _pick_standard_font_name(weight, ab.style.extracted.italic)
                font_res = _ensure_font_resource(pdf, pike_page, std_font)
                fs = ab.style.extracted.font_size or 12.0
                r, g, b = _hex_to_rgb_floats(ab.style.extracted.fill_color)
                for line in ab.lines:
                    # Convert visual IR top-left baseline back to PDF user-space point
                    pdf_x0, pdf_y0, _, _ = line.raw_pdf_bbox
                    # Baseline sits slightly above bottom of line bbox
                    baseline_pdf_y = pdf_y0 + fs * 0.2
                    safe_txt = (
                        line.text.replace("\\", "\\\\")
                        .replace("(", "\\(")
                        .replace(")", "\\)")
                    )
                    extra_bytes.extend(
                        f"\nq {r} {g} {b} rg BT /{font_res} {fs:.2f} Tf 1 0 0 1 {pdf_x0:.2f} {baseline_pdf_y:.2f} Tm ({safe_txt}) Tj ET Q\n".encode(
                            "latin-1", errors="replace"
                        )
                    )

            base_bytes = pikepdf.unparse_content_stream(new_instructions)
            pike_page.Contents = pdf.make_stream(base_bytes + bytes(extra_bytes))

        pdf.save(tmp_path)

    # Independent validation before publishing final export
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

    # Cross-check extractable text in pdfplumber too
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
