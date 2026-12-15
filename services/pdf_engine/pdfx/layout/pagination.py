"""Layout reflow, header/footer/page-number detection, and automatic pagination."""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

from pdfx.exceptions import PdfxError
from pdfx.geometry.transforms import ir_bbox_to_pdf
from pdfx.ir.models import (
    BBox,
    ConfidenceScores,
    DocumentIR,
    ExtractedTextStyle,
    HeaderFooterCandidate,
    InferredTextStyle,
    PageIR,
    TableElement,
    TextBlockElement,
    TextLine,
    TextSpan,
    TextStyle,
)


_PAGE_OF_RE = re.compile(r"^(Page\s+)(\d+)(\s+of\s+)(\d+)$", re.IGNORECASE)
_PAGE_N_RE = re.compile(r"^(Page\s+)(\d+)$", re.IGNORECASE)
_ZERO_PADDED_RE = re.compile(r"^0+\d+$")
_ROMAN_RE = re.compile(r"^[ivxlcdm]+$", re.IGNORECASE)


def _to_roman(num: int, upper: bool = False) -> str:
    vals = [
        (1000, "m"), (900, "cm"), (500, "d"), (400, "cd"),
        (100, "c"), (90, "xc"), (50, "l"), (40, "xl"),
        (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i"),
    ]
    res = []
    n = max(1, num)
    for v, s in vals:
        while n >= v:
            res.append(s)
            n -= v
    out = "".join(res)
    return out.upper() if upper else out


def classify_page_number_pattern(text: str) -> Optional[str]:
    s = text.strip()
    if _PAGE_OF_RE.match(s):
        return "page_x_of_y"
    if _PAGE_N_RE.match(s):
        return "page_x"
    if _ZERO_PADDED_RE.match(s) and len(s) >= 2:
        return f"zero_padded_{len(s)}"
    if s.isdigit():
        return "numeric"
    if _ROMAN_RE.match(s) and len(s) <= 7:
        return "roman_upper" if s.isupper() else "roman_lower"
    return None


def format_page_number(pattern: str, page_num_1based: int, total_pages: int) -> str:
    if pattern == "page_x_of_y":
        return f"Page {page_num_1based} of {total_pages}"
    if pattern == "page_x":
        return f"Page {page_num_1based}"
    if pattern.startswith("zero_padded_"):
        width = int(pattern.split("_")[-1])
        return str(page_num_1based).zfill(width)
    if pattern == "roman_upper":
        return _to_roman(page_num_1based, upper=True)
    if pattern == "roman_lower":
        return _to_roman(page_num_1based, upper=False)
    return str(page_num_1based)


def detect_headers_footers_and_numbering(doc_ir: DocumentIR) -> DocumentIR:
    """Identify recurring top/bottom bands & page numbering patterns across multi-page documents."""
    pages = doc_ir.pages
    if not pages:
        return doc_ir

    header_buckets: Dict[str, List[Tuple[int, TextBlockElement]]] = defaultdict(list)
    footer_buckets: Dict[str, List[Tuple[int, TextBlockElement]]] = defaultdict(list)

    for p in pages:
        p.header_footer_candidates = []
        vh = p.geometry.visual_height
        top_band = vh * 0.12
        bot_band = vh * 0.88
        for blk in p.text_blocks:
            txt = blk.content.strip()
            if not txt:
                continue
            if blk.bbox[1] <= top_band:
                pat = classify_page_number_pattern(txt)
                key = f"PAT:{pat}" if pat else f"TXT:{txt}"
                header_buckets[key].append((p.index, blk))
            elif blk.bbox[3] >= bot_band:
                pat = classify_page_number_pattern(txt)
                key = f"PAT:{pat}" if pat else f"TXT:{txt}"
                footer_buckets[key].append((p.index, blk))

    detected_pattern: Optional[str] = None
    min_recurrence = 2 if len(pages) >= 2 else 999

    for bucket_map, role in ((header_buckets, "header"), (footer_buckets, "footer")):
        for key, items in bucket_map.items():
            distinct_pages = len({pi for pi, _ in items})
            is_pat = key.startswith("PAT:")
            if distinct_pages >= min_recurrence or (is_pat and role == "footer" and len(items) >= 1):
                pat_name = key[4:] if is_pat else None
                if pat_name:
                    detected_pattern = pat_name
                for pi, blk in items:
                    cand_role = "page_number" if pat_name else role
                    blk.role = cand_role  # type: ignore[assignment]
                    blk.layout_policy = "repeated"
                    pages[pi].header_footer_candidates.append(
                        HeaderFooterCandidate(
                            role=cand_role,  # type: ignore[arg-type]
                            text=blk.content.strip(),
                            pattern=pat_name,
                            bbox=blk.bbox,
                            font_size=blk.style.extracted.font_size or 10.0,
                            confidence=0.9 if distinct_pages >= 2 else 0.72,
                        )
                    )

    if detected_pattern:
        doc_ir.document.page_number_pattern = detected_pattern

    # Safe blank-page classification
    for p in pages:
        has_content = bool(p.text_blocks or p.images or p.tables)
        joined = " ".join(b.content.lower() for b in p.text_blocks)
        if not has_content or "intentionally" in joined and "blank" in joined:
            p.is_intentional_blank = True

    return doc_ir


def _make_reconstructed_block(
    page: PageIR,
    text: str,
    bbox: BBox,
    style: TextStyle,
    role: str = "body",
    layout_policy: str = "flow",
) -> TextBlockElement:
    fs = style.extracted.font_size or 12.0
    line_h = style.inferred.line_height or fs * 1.25
    raw_lines = text.split("\n")
    ir_lines: List[TextLine] = []
    for i, ltxt in enumerate(raw_lines):
        ly0 = round(bbox[1] + i * line_h, 2)
        ly1 = round(ly0 + fs, 2)
        lbox: BBox = (bbox[0], ly0, bbox[2], ly1)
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
    return TextBlockElement(
        id=f"{page.id}-tb-{uuid.uuid4().hex[:8]}",
        page_id=page.id,
        source_type="reconstructed",
        editability="reconstructed_editable",
        layout_policy=layout_policy,  # type: ignore[arg-type]
        role=role,  # type: ignore[arg-type]
        bbox=bbox,
        raw_pdf_bbox=ir_bbox_to_pdf(bbox, page.geometry),
        content=text,
        lines=ir_lines,
        style=style,
        confidence=ConfidenceScores(overall=0.95, text=1.0, geometry=0.95, font=0.9, reading_order=0.95),
    )


def create_continuation_page(
    doc_ir: DocumentIR,
    template_page_index: int,
    insert_after_index: Optional[int] = None,
) -> PageIR:
    """Create a new PageIR inheriting page geometry, headers/footers, and updated numbering."""
    tmpl = doc_ir.pages[max(0, min(template_page_index, len(doc_ir.pages) - 1))]
    insert_pos = (insert_after_index + 1) if insert_after_index is not None else len(doc_ir.pages)
    insert_pos = max(0, min(insert_pos, len(doc_ir.pages)))
    new_page_id = f"{doc_ir.document.id}-p{insert_pos}-{uuid.uuid4().hex[:4]}"
    new_page = PageIR(
        id=new_page_id,
        index=insert_pos,
        displayed_page_number=str(insert_pos + 1),
        page_class="native_text",
        geometry=tmpl.geometry.model_copy(deep=True),
        is_generated=True,
        source_page_index=tmpl.source_page_index if tmpl.source_page_index is not None else tmpl.index,
    )

    doc_ir.pages.insert(insert_pos, new_page)
    for idx, p in enumerate(doc_ir.pages):
        p.index = idx
        p.displayed_page_number = str(idx + 1)
    total_pages = len(doc_ir.pages)
    doc_ir.document.page_count = total_pages

    pattern = doc_ir.document.page_number_pattern or "numeric"
    # Carry forward recurring header/footer/page_number blocks from template
    for cand in tmpl.header_footer_candidates:
        txt = cand.text
        if cand.role == "page_number":
            txt = format_page_number(cand.pattern or pattern, new_page.index + 1, total_pages)
        style = TextStyle(
            extracted=ExtractedTextStyle(font_name="Helvetica", font_size=cand.font_size, fill_color="#334155"),
            inferred=InferredTextStyle(font_family_fallback="Helvetica", alignment="left"),
        )
        new_page.text_blocks.append(
            _make_reconstructed_block(
                new_page,
                txt,
                cand.bbox,
                style,
                role=cand.role,
                layout_policy="repeated",
            )
        )
        new_page.header_footer_candidates.append(cand.model_copy(update={"text": txt}))

    # Update existing "Page X of Y" total counts across document
    for p in doc_ir.pages:
        for blk in p.text_blocks:
            if blk.role == "page_number" and _PAGE_OF_RE.match(blk.content.strip()):
                updated_txt = format_page_number("page_x_of_y", p.index + 1, total_pages)
                blk.content = updated_txt
                if blk.lines:
                    blk.lines[0].text = updated_txt
                    if blk.lines[0].spans:
                        blk.lines[0].spans[0].text = updated_txt
                blk.source_type = "reconstructed"
                blk.editability = "reconstructed_editable"

    return new_page


def reflow_page_blocks_and_paginate(doc_ir: DocumentIR, page_index: int, changed_block_id: str, delta_y: float) -> List[int]:
    """Shift subsequent flow blocks vertically when a block grows/shrinks; spill overflow to continuation page."""
    affected_pages = [page_index]
    page = doc_ir.pages[page_index]
    changed = next((b for b in page.text_blocks if b.id == changed_block_id), None)
    if changed is None or abs(delta_y) < 0.5:
        return affected_pages

    bottom_limit = page.geometry.visual_height - 54.0
    # Shift all subsequent flow body blocks below the changed block's top edge
    following = sorted(
        [
            b
            for b in page.text_blocks
            if b.id != changed_block_id
            and b.layout_policy == "flow"
            and b.role == "body"
            and b.bbox[1] >= changed.bbox[1]
        ],
        key=lambda b: b.bbox[1],
    )

    overflow_blocks: List[TextBlockElement] = []
    for blk in following:
        nx0, ny0, nx1, ny1 = blk.bbox[0], round(blk.bbox[1] + delta_y, 2), blk.bbox[2], round(blk.bbox[3] + delta_y, 2)
        if ny1 > bottom_limit:
            overflow_blocks.append(blk)
        else:
            blk.bbox = (nx0, ny0, nx1, ny1)
            blk.raw_pdf_bbox = ir_bbox_to_pdf(blk.bbox, page.geometry)
            for ln in blk.lines:
                ln.bbox = (ln.bbox[0], round(ln.bbox[1] + delta_y, 2), ln.bbox[2], round(ln.bbox[3] + delta_y, 2))
                ln.raw_pdf_bbox = ir_bbox_to_pdf(ln.bbox, page.geometry)
                ln.baseline_y = round(ln.baseline_y + delta_y, 2)
                for sp in ln.spans:
                    sp.bbox = ln.bbox
                    sp.raw_pdf_bbox = ln.raw_pdf_bbox
                    sp.baseline_y = ln.baseline_y

    # Also check if changed block itself overflows bottom_limit -> split lines onto continuation page!
    if changed.bbox[3] > bottom_limit and len(changed.lines) > 1:
        keep_lines = [ln for ln in changed.lines if ln.bbox[3] <= bottom_limit]
        spill_lines = [ln for ln in changed.lines if ln.bbox[3] > bottom_limit]
        if keep_lines and spill_lines:
            changed.lines = keep_lines
            changed.content = "\n".join(ln.text for ln in keep_lines)
            changed.bbox = (changed.bbox[0], changed.bbox[1], changed.bbox[2], keep_lines[-1].bbox[3])
            changed.raw_pdf_bbox = ir_bbox_to_pdf(changed.bbox, page.geometry)
            spill_text = "\n".join(ln.text for ln in spill_lines)
            next_page = doc_ir.pages[page_index + 1] if page_index + 1 < len(doc_ir.pages) else create_continuation_page(doc_ir, page_index)
            affected_pages.append(next_page.index)
            fs = changed.style.extracted.font_size or 12.0
            lh = fs * 1.25
            top_y = 72.0
            spill_h = max(lh, len(spill_lines) * lh)
            spill_box: BBox = (changed.bbox[0], top_y, changed.bbox[2], round(top_y + spill_h, 2))
            next_page.text_blocks.append(
                _make_reconstructed_block(next_page, spill_text, spill_box, changed.style)
            )

    if overflow_blocks:
        next_page = doc_ir.pages[page_index + 1] if page_index + 1 < len(doc_ir.pages) else create_continuation_page(doc_ir, page_index)
        if next_page.index not in affected_pages:
            affected_pages.append(next_page.index)
        page.text_blocks = [b for b in page.text_blocks if b not in overflow_blocks]
        y_cursor = 72.0
        for ob in overflow_blocks:
            h = ob.bbox[3] - ob.bbox[1]
            new_box: BBox = (ob.bbox[0], y_cursor, ob.bbox[2], round(y_cursor + h, 2))
            next_page.text_blocks.append(
                _make_reconstructed_block(next_page, ob.content, new_box, ob.style)
            )
            y_cursor += h + 10.0

    return affected_pages


def paginate_overflowing_table(doc_ir: DocumentIR, page_index: int, table: TableElement) -> List[int]:
    """Split an overflowing table onto a continuation page while repeating the header row."""
    page = doc_ir.pages[page_index]
    bottom_limit = page.geometry.visual_height - 54.0
    if table.bbox[3] <= bottom_limit or table.row_count <= 2:
        return [page_index]

    from pdfx.tables.extractor import recalculate_table_layout

    # Find last row index that fits before bottom_limit
    y_acc = table.bbox[1]
    split_row = 1
    for ri, rh in enumerate(table.row_heights):
        if y_acc + rh <= bottom_limit or ri == 0:
            y_acc += rh
            split_row = ri + 1
        else:
            break
    if split_row >= table.row_count:
        return [page_index]

    header_cells = [c.model_copy(deep=True) for c in table.cells if c.row_index == 0] if table.has_header_row else []
    cont_cells = [c.model_copy(deep=True) for c in table.cells if c.row_index >= split_row]
    cont_heights = ([table.row_heights[0]] if table.has_header_row else []) + table.row_heights[split_row:]

    # Trim original table
    table.cells = [c for c in table.cells if c.row_index < split_row]
    table.row_heights = table.row_heights[:split_row]
    table.row_count = split_row
    recalculate_table_layout(table)

    # Create continuation table on a generated page (insert after page_index if next page already has content)
    if page_index + 1 < len(doc_ir.pages) and doc_ir.pages[page_index + 1].is_generated:
        next_page = doc_ir.pages[page_index + 1]
    else:
        next_page = create_continuation_page(doc_ir, page_index, insert_after_index=page_index)

    header_bottom = max([72.0] + [c.bbox[3] + 18.0 for c in next_page.header_footer_candidates if c.role == "header"])
    new_cells = []
    row_offset = 1 if table.has_header_row else 0
    for hc in header_cells:
        hc.id = f"{table.id}-cont-h-{hc.col_index}-{uuid.uuid4().hex[:4]}"
        hc.row_index = 0
        new_cells.append(hc)
    for cc in cont_cells:
        cc.id = f"{table.id}-cont-{cc.row_index}-{cc.col_index}-{uuid.uuid4().hex[:4]}"
        cc.row_index = (cc.row_index - split_row) + row_offset
        new_cells.append(cc)

    cont_tbl = TableElement(
        id=f"{next_page.id}-tbl-{uuid.uuid4().hex[:6]}",
        page_id=next_page.id,
        source_type="reconstructed",
        bbox=(table.bbox[0], round(header_bottom, 2), table.bbox[2], round(header_bottom + sum(cont_heights), 2)),
        row_count=len(cont_heights),
        col_count=table.col_count,
        has_header_row=table.has_header_row,
        col_widths=list(table.col_widths),
        row_heights=cont_heights,
        cells=new_cells,
        border_color=table.border_color,
        confidence=table.confidence,
        warnings=["Continuation table generated on new page; header row repeated."],
    )
    recalculate_table_layout(cont_tbl, only_expand_row=-1)
    next_page.tables.append(cont_tbl)
    return [page_index, next_page.index]


def delete_page_safely(doc_ir: DocumentIR, page_index: int, force: bool = False) -> DocumentIR:
    """Delete a page only if safe or explicitly confirmed (`force=True`)."""
    if len(doc_ir.pages) <= 1:
        raise PdfxError("ELEMENT_NOT_EDITABLE", "Cannot delete the only remaining page.", status_code=400)
    if page_index < 0 or page_index >= len(doc_ir.pages):
        raise PdfxError("ELEMENT_NOT_FOUND", "Page index out of range.", status_code=404)

    target = doc_ir.pages[page_index]
    has_non_repeated_content = bool(
        [b for b in target.text_blocks if b.role == "body"] or target.images or target.tables
    )
    if (has_non_repeated_content or target.is_intentional_blank) and not force:
        reason = (
            "Page appears intentionally blank or contains non-body visual elements; confirm deletion explicitly."
            if target.is_intentional_blank and not has_non_repeated_content
            else "Page contains content; confirm deletion explicitly."
        )
        raise PdfxError(
            "ELEMENT_NOT_EDITABLE",
            reason,
            status_code=409,
            details={"requires_confirmation": True, "is_intentional_blank": target.is_intentional_blank},
        )

    doc_ir.pages.pop(page_index)
    for idx, p in enumerate(doc_ir.pages):
        p.index = idx
        p.displayed_page_number = str(idx + 1)
    doc_ir.document.page_count = len(doc_ir.pages)
    doc_ir.document.document_version += 1
    return doc_ir
