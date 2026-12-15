"""Single tested geometry module for PDF <-> IR <-> Browser Viewport conversions."""

from __future__ import annotations

from typing import Tuple

from pdfx.ir.models import BBox, PageGeometry


def normalize_rotation(rotation: int) -> int:
    r = int(rotation) % 360
    if r not in (0, 90, 180, 270):
        return 0
    return r


def compute_visual_dimensions(
    crop_box: BBox,
    rotation: int,
    user_unit: float = 1.0,
) -> Tuple[float, float]:
    """Return (visual_width, visual_height) in points after applying CropBox and Rotate."""
    cx0, cy0, cx1, cy1 = crop_box
    w = abs(cx1 - cx0) * user_unit
    h = abs(cy1 - cy0) * user_unit
    rot = normalize_rotation(rotation)
    if rot in (90, 270):
        return (h, w)
    return (w, h)


def pdf_point_to_ir(x: float, y: float, geometry: PageGeometry) -> Tuple[float, float]:
    """Convert a PDF user-space point (bottom-left origin) to canonical IR top-left visual coordinates."""
    cx0, cy0, cx1, cy1 = geometry.crop_box
    u = geometry.user_unit or 1.0
    w = abs(cx1 - cx0)
    h = abs(cy1 - cy0)
    rx = x - cx0
    ry = y - cy0
    rot = normalize_rotation(geometry.rotation)

    if rot == 0:
        ir_x, ir_y = rx, h - ry
    elif rot == 90:
        ir_x, ir_y = ry, rx
    elif rot == 180:
        ir_x, ir_y = w - rx, ry
    else:  # 270
        ir_x, ir_y = h - ry, w - rx

    return (ir_x * u, ir_y * u)


def ir_point_to_pdf(ir_x: float, ir_y: float, geometry: PageGeometry) -> Tuple[float, float]:
    """Convert canonical IR top-left visual coordinates back to PDF user-space point."""
    cx0, cy0, cx1, cy1 = geometry.crop_box
    u = geometry.user_unit or 1.0
    ix = ir_x / u
    iy = ir_y / u
    w = abs(cx1 - cx0)
    h = abs(cy1 - cy0)
    rot = normalize_rotation(geometry.rotation)

    if rot == 0:
        rx, ry = ix, h - iy
    elif rot == 90:
        rx, ry = iy, ix
    elif rot == 180:
        rx, ry = w - ix, iy
    else:  # 270
        rx, ry = w - iy, h - ix

    return (cx0 + rx, cy0 + ry)


def pdf_bbox_to_ir(bbox: BBox, geometry: PageGeometry) -> BBox:
    """Transform a PDF user-space bbox [x0, y0, x1, y1] to normalized IR [x0, y0, x1, y1]."""
    x0, y0, x1, y1 = bbox
    p1 = pdf_point_to_ir(x0, y0, geometry)
    p2 = pdf_point_to_ir(x1, y1, geometry)
    return (
        min(p1[0], p2[0]),
        min(p1[1], p2[1]),
        max(p1[0], p2[0]),
        max(p1[1], p2[1]),
    )


def ir_bbox_to_pdf(bbox: BBox, geometry: PageGeometry) -> BBox:
    """Transform a canonical IR bbox [x0, y0, x1, y1] back to PDF user-space [x0, y0, x1, y1]."""
    x0, y0, x1, y1 = bbox
    p1 = ir_point_to_pdf(x0, y0, geometry)
    p2 = ir_point_to_pdf(x1, y1, geometry)
    return (
        min(p1[0], p2[0]),
        min(p1[1], p2[1]),
        max(p1[0], p2[0]),
        max(p1[1], p2[1]),
    )


def ir_bbox_to_viewport(bbox: BBox, scale: float) -> BBox:
    """Scale canonical IR points into rendered browser CSS pixels."""
    return (bbox[0] * scale, bbox[1] * scale, bbox[2] * scale, bbox[3] * scale)


def viewport_bbox_to_ir(bbox: BBox, scale: float) -> BBox:
    """Convert browser CSS pixels back to canonical IR points."""
    s = scale or 1.0
    return (bbox[0] / s, bbox[1] / s, bbox[2] / s, bbox[3] / s)
