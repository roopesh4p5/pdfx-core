"""Table detection, cell/row/column editing, and continuation pagination."""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional, Tuple

from pdfx.exceptions import PdfxError
from pdfx.geometry.transforms import ir_bbox_to_pdf
from pdfx.ir.models import (
    BBox,
    ConfidenceScores,
    PageIR,
    TableCell,
    TableElement,
)


_LIGATURES = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
}


def _clean_cell_text(s: str) -> str:
    for k, v in _LIGATURES.items():
        if k in s:
            s = s.replace(k, v)
    return s


def _median_cell_font_size(chars: List[Dict[str, Any]], cx0: float, cy0: float, cx1: float, cy1: float, ox: float, oy: float) -> float:
    sizes: List[float] = []
    for ch in chars:
        mx = (float(ch["x0"]) + float(ch["x1"])) / 2.0 - ox
        my = (float(ch["top"]) + float(ch["bottom"])) / 2.0 - oy
        if cx0 <= mx <= cx1 and cy0 <= my <= cy1:
            fs = float(ch.get("width", 0)) if ch.get("upright") is False else float(ch.get("size", 0))
            if 5.0 <= fs <= 36.0:
                sizes.append(fs)
    if not sizes:
        return 9.0
    sizes.sort()
    return round(sizes[len(sizes) // 2], 1)
def extract_tables_from_plumber(
    plumber_page: Any,
    page_id: str,
    offset_x: float,
    offset_y: float,
    visual_w: float,
    visual_h: float,
) -> List[TableElement]:
    """Detect structured tables using pdfplumber with explicit confidence scores."""
    tables: List[TableElement] = []
    page_chars = getattr(plumber_page, "chars", []) or []
    # Only auto-detect explicit bordered/ruled tables so paragraphs near divider lines are never swallowed
    found = plumber_page.find_tables() or []
    strategy_conf = 0.92

    for t_idx, tbl in enumerate(found):
        rows_data = tbl.extract() or []
        if len(rows_data) < 2 or max((len(r) for r in rows_data), default=0) < 2:
            continue
        tx0 = max(0.0, float(tbl.bbox[0]) - offset_x)
        ty0 = max(0.0, float(tbl.bbox[1]) - offset_y)
        tx1 = min(visual_w, float(tbl.bbox[2]) - offset_x)
        ty1 = min(visual_h, float(tbl.bbox[3]) - offset_y)
        if tx1 <= tx0 or ty1 <= ty0:
            continue
        tbbox: BBox = (round(tx0, 2), round(ty0, 2), round(tx1, 2), round(ty1, 2))
        row_count = len(rows_data)
        col_count = max(len(r) for r in rows_data)
        col_w = round((tx1 - tx0) / col_count, 2)
        row_h = round((ty1 - ty0) / row_count, 2)

        cells: List[TableCell] = []
        # Use pdfplumber row cell boxes when row count matches, else uniform grid
        plumber_rows = getattr(tbl, "rows", [])
        for r_i, r_vals in enumerate(rows_data):
            p_cells = plumber_rows[r_i].cells if r_i < len(plumber_rows) else []
            for c_i in range(col_count):
                val = _clean_cell_text((r_vals[c_i] or "").strip()) if c_i < len(r_vals) else ""
                if c_i < len(p_cells) and p_cells[c_i] is not None:
                    cx0 = max(tx0, float(p_cells[c_i][0]) - offset_x)
                    cy0 = max(ty0, float(p_cells[c_i][1]) - offset_y)
                    cx1 = min(tx1, float(p_cells[c_i][2]) - offset_x)
                    cy1 = min(ty1, float(p_cells[c_i][3]) - offset_y)
                    cbbox: BBox = (round(cx0, 2), round(cy0, 2), round(cx1, 2), round(cy1, 2))
                else:
                    cbbox = (
                        round(tx0 + c_i * col_w, 2),
                        round(ty0 + r_i * row_h, 2),
                        round(tx0 + (c_i + 1) * col_w, 2),
                        round(ty0 + (r_i + 1) * row_h, 2),
                    )
                cell_fs = _median_cell_font_size(page_chars, cbbox[0], cbbox[1], cbbox[2], cbbox[3], offset_x, offset_y)
                cells.append(
                    TableCell(
                        id=f"{page_id}-tbl-{t_idx}-r{r_i}-c{c_i}",
                        row_index=r_i,
                        col_index=c_i,
                        bbox=cbbox,
                        text=val,
                        font_size=cell_fs,
                        fill_color="#f1f5f9" if r_i == 0 else None,
                    )
                )

        # Compute actual col_widths & row_heights from first row/col
        col_widths = [
            round(
                next((c.bbox[2] - c.bbox[0] for c in cells if c.row_index == 0 and c.col_index == ci), col_w),
                2,
            )
            for ci in range(col_count)
        ]
        row_heights = [
            round(
                next((c.bbox[3] - c.bbox[1] for c in cells if c.row_index == ri and c.col_index == 0), row_h),
                2,
            )
            for ri in range(row_count)
        ]

        warnings: List[str] = []
        if strategy_conf < 0.8:
            warnings.append("Table inferred from text alignment without explicit grid lines; verify cell boundaries.")

        tables.append(
            TableElement(
                id=f"{page_id}-tbl-{t_idx}",
                page_id=page_id,
                bbox=tbbox,
                original_bbox=tbbox,
                row_count=row_count,
                col_count=col_count,
                has_header_row=True,
                col_widths=col_widths,
                row_heights=row_heights,
                cells=cells,
                confidence=ConfidenceScores(
                    overall=strategy_conf,
                    text=0.9,
                    geometry=strategy_conf,
                    font=0.8,
                    reading_order=0.85,
                ),
                warnings=warnings,
            )
        )
    return tables


def recalculate_table_layout(table: TableElement, only_expand_row: Optional[int] = None) -> TableElement:
    """Recompute all cell bounding boxes & overall table bbox without inflating untouched rows."""
    x0, y0, _, _ = table.bbox
    y_cursor = y0
    new_cells: List[TableCell] = []
    cell_map: Dict[Tuple[int, int], TableCell] = {(c.row_index, c.col_index): c for c in table.cells}

    for ri in range(table.row_count):
        rh = table.row_heights[ri] if ri < len(table.row_heights) else 24.0
        if only_expand_row is None or only_expand_row == ri:
            needed_h = 18.0
            for ci in range(table.col_count):
                c = cell_map.get((ri, ci))
                if c and c.text:
                    cw = table.col_widths[ci] if ci < len(table.col_widths) else 80.0
                    fs = c.font_size or 9.0
                    chars_per_line = max(4, int((cw - 8) / (fs * 0.48)))
                    lines = sum(max(1, (len(p) + chars_per_line - 1) // chars_per_line) for p in c.text.split("\n"))
                    needed_h = max(needed_h, round(lines * (fs * 1.25) + 6.0, 2))
            rh = max(rh, needed_h)
            if ri < len(table.row_heights):
                table.row_heights[ri] = rh

        x_cursor = x0
        for ci in range(table.col_count):
            cw = table.col_widths[ci] if ci < len(table.col_widths) else 80.0
            cbbox: BBox = (round(x_cursor, 2), round(y_cursor, 2), round(x_cursor + cw, 2), round(y_cursor + rh, 2))
            existing = cell_map.get((ri, ci))
            if existing:
                existing.bbox = cbbox
                new_cells.append(existing)
            else:
                new_cells.append(
                    TableCell(
                        id=f"{table.id}-c-{uuid.uuid4().hex[:6]}",
                        row_index=ri,
                        col_index=ci,
                        bbox=cbbox,
                        text="",
                    )
                )
            x_cursor += cw
        y_cursor += rh

    total_w = sum(table.col_widths)
    total_h = sum(table.row_heights)
    table.bbox = (round(x0, 2), round(y0, 2), round(x0 + total_w, 2), round(y0 + total_h, 2))
    table.cells = new_cells
    return table


def apply_table_operation(
    page: PageIR,
    table_id: Optional[str],
    operation_type: str,
    row_index: Optional[int] = None,
    col_index: Optional[int] = None,
    text: Optional[str] = None,
    bbox: Optional[BBox] = None,
    has_header_row: Optional[bool] = None,
) -> Tuple[TableElement, str]:
    """Perform table create, cell edit, row/col insert/delete, or configuration update."""
    if operation_type == "insert_table":
        tbbox = bbox or (72.0, 180.0, 472.0, 276.0)
        rows, cols = 3, 3
        cw = round((tbbox[2] - tbbox[0]) / cols, 2)
        rh = 24.0
        cells = [
            TableCell(
                id=f"{page.id}-tbl-cell-{r}-{c}",
                row_index=r,
                col_index=c,
                bbox=(round(tbbox[0] + c * cw, 2), round(tbbox[1] + r * rh, 2), round(tbbox[0] + (c + 1) * cw, 2), round(tbbox[1] + (r + 1) * rh, 2)),
                text=f"Header {c + 1}" if r == 0 else "",
                fill_color="#f1f5f9" if r == 0 else None,
            )
            for r in range(rows)
            for c in range(cols)
        ]
        tbl = TableElement(
            id=f"{page.id}-tbl-{uuid.uuid4().hex[:6]}",
            page_id=page.id,
            source_type="reconstructed",
            bbox=tbbox,
            row_count=rows,
            col_count=cols,
            col_widths=[cw] * cols,
            row_heights=[rh] * rows,
            cells=cells,
            confidence=ConfidenceScores(overall=1.0, text=1.0, geometry=1.0, font=1.0, reading_order=1.0),
        )
        recalculate_table_layout(tbl)
        page.tables.append(tbl)
        return tbl, "table_insert"

    tbl = next((t for t in page.tables if t.id == table_id), None)
    if tbl is None:
        raise PdfxError("ELEMENT_NOT_FOUND", f"Table '{table_id}' not found.", status_code=404)

    if tbl.original_bbox is None:
        tbl.original_bbox = tbl.bbox
    tbl.source_type = "reconstructed"

    if has_header_row is not None:
        tbl.has_header_row = has_header_row

    if operation_type == "edit_table_cell":
        if row_index is None or col_index is None:
            raise PdfxError("INVALID_FILE", "row_index and col_index are required.", status_code=400)
        cell = next((c for c in tbl.cells if c.row_index == row_index and c.col_index == col_index), None)
        if cell is None:
            raise PdfxError("ELEMENT_NOT_FOUND", "Table cell not found.", status_code=404)
        cell.text = text or ""
        recalculate_table_layout(tbl, only_expand_row=row_index)
        return tbl, "table_cell_edit"

    if operation_type == "insert_table_row":
        insert_at = row_index if row_index is not None else tbl.row_count
        insert_at = max(0, min(tbl.row_count, insert_at))
        for c in tbl.cells:
            if c.row_index >= insert_at:
                c.row_index += 1
        tbl.row_heights.insert(insert_at, 24.0)
        tbl.row_count += 1
        for ci in range(tbl.col_count):
            tbl.cells.append(
                TableCell(
                    id=f"{tbl.id}-r{insert_at}-c{ci}-{uuid.uuid4().hex[:4]}",
                    row_index=insert_at,
                    col_index=ci,
                    bbox=(0, 0, 10, 10),
                    text="",
                )
            )
        recalculate_table_layout(tbl, only_expand_row=insert_at)
        return tbl, "table_row_insert"

    if operation_type == "delete_table_row":
        if tbl.row_count <= 1:
            raise PdfxError("ELEMENT_NOT_EDITABLE", "Cannot delete the last remaining table row.", status_code=400)
        del_at = row_index if row_index is not None else tbl.row_count - 1
        tbl.cells = [c for c in tbl.cells if c.row_index != del_at]
        for c in tbl.cells:
            if c.row_index > del_at:
                c.row_index -= 1
        if 0 <= del_at < len(tbl.row_heights):
            tbl.row_heights.pop(del_at)
        tbl.row_count -= 1
        recalculate_table_layout(tbl)
        return tbl, "table_row_delete"

    if operation_type == "insert_table_column":
        insert_at = col_index if col_index is not None else tbl.col_count
        insert_at = max(0, min(tbl.col_count, insert_at))
        for c in tbl.cells:
            if c.col_index >= insert_at:
                c.col_index += 1
        new_col_w = 72.0
        tbl.col_widths.insert(insert_at, new_col_w)
        # Keep total table width within page margins when inserting a column
        max_tbl_w = max(120.0, page.geometry.visual_width - tbl.bbox[0] - 24.0)
        total_w = sum(tbl.col_widths)
        if total_w > max_tbl_w:
            scale = max_tbl_w / total_w
            tbl.col_widths = [round(max(24.0, w * scale), 2) for w in tbl.col_widths]
        tbl.col_count += 1
        for ri in range(tbl.row_count):
            tbl.cells.append(
                TableCell(
                    id=f"{tbl.id}-r{ri}-c{insert_at}-{uuid.uuid4().hex[:4]}",
                    row_index=ri,
                    col_index=insert_at,
                    bbox=(0, 0, 10, 10),
                    text="New" if ri == 0 and tbl.has_header_row else "",
                    fill_color="#f1f5f9" if ri == 0 and tbl.has_header_row else None,
                )
            )
        recalculate_table_layout(tbl, only_expand_row=None)
        return tbl, "table_col_insert"

    if operation_type in ("move_table", "resize_table"):
        if bbox is None:
            raise PdfxError("INVALID_FILE", "bbox is required for move/resize table.", status_code=400)
        nx0, ny0, nx1, ny1 = [round(float(v), 2) for v in bbox]
        old_w = max(24.0, sum(tbl.col_widths) or (tbl.bbox[2] - tbl.bbox[0]))
        old_h = max(18.0, sum(tbl.row_heights) or (tbl.bbox[3] - tbl.bbox[1]))
        target_w = max(tbl.col_count * 24.0, nx1 - nx0)
        target_h = max(tbl.row_count * 18.0, ny1 - ny0)
        if operation_type == "resize_table":
            w_scale = target_w / old_w
            h_scale = target_h / old_h
            tbl.col_widths = [round(max(24.0, w * w_scale), 2) for w in tbl.col_widths]
            tbl.row_heights = [round(max(18.0, h * h_scale), 2) for h in tbl.row_heights]
        tbl.bbox = (nx0, ny0, round(nx0 + sum(tbl.col_widths), 2), round(ny0 + sum(tbl.row_heights), 2))
        recalculate_table_layout(
            tbl,
            only_expand_row=-1 if operation_type == "move_table" else None,
        )
        return tbl, operation_type

    if operation_type == "delete_table_column":
        if tbl.col_count <= 1:
            raise PdfxError("ELEMENT_NOT_EDITABLE", "Cannot delete the last remaining table column.", status_code=400)
        del_at = col_index if col_index is not None else tbl.col_count - 1
        tbl.cells = [c for c in tbl.cells if c.col_index != del_at]
        for c in tbl.cells:
            if c.col_index > del_at:
                c.col_index -= 1
        if 0 <= del_at < len(tbl.col_widths):
            tbl.col_widths.pop(del_at)
        tbl.col_count -= 1
        recalculate_table_layout(tbl)
        return tbl, "table_col_delete"

    raise PdfxError("INVALID_FILE", f"Unsupported table operation '{operation_type}'.", status_code=400)
