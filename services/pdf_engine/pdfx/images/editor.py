"""Image insertion, replacement, move, resize (aspect-ratio preserving), crop, and deletion."""

from __future__ import annotations

import io
import shutil
import uuid
from pathlib import Path
from typing import Callable, List, Optional, Set, Tuple

import pikepdf
from PIL import Image

from pdfx.exceptions import PdfxError
from pdfx.geometry.transforms import ir_bbox_to_pdf
from pdfx.ir.models import BBox, ConfidenceScores, ImageElement, PageGeometry, PageIR


def _inspect_image_file(img_path: Path) -> Tuple[int, int, str]:
    with Image.open(img_path) as im:
        return im.width, im.height, im.mode


def _find_xobject_recursive(
    resources: object,
    target_name: str,
    visited: Set[int],
    depth: int = 0,
) -> Optional[object]:
    if depth > 4 or resources is None:
        return None
    try:
        xobjs = resources.get("/XObject") if hasattr(resources, "get") else None  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        return None
    if not xobjs:
        return None
    for name, ref in xobjs.items():
        if str(name).lstrip("/") == target_name:
            return ref
    for _, ref in xobjs.items():
        try:
            obj_id = id(ref)
            if obj_id in visited:
                continue
            visited.add(obj_id)
            if hasattr(ref, "get") and str(ref.get("/Subtype")) == "/Form":
                found = _find_xobject_recursive(ref.get("/Resources"), target_name, visited, depth + 1)
                if found is not None:
                    return found
        except Exception:  # noqa: BLE001
            continue
    return None


def extract_element_image_png(
    src_pdf_path: Path,
    page_index: int,
    img_el: ImageElement,
    dest_path: Path,
    page_geometry: PageGeometry,
    password: Optional[str] = None,
    render_fallback_fn: Optional[Callable[[Path, int, float], bytes]] = None,
) -> Path:
    """Materialize any ImageElement (uploaded asset or native PDF XObject) to a standalone PNG."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if img_el.asset_path and Path(img_el.asset_path).exists():
        with Image.open(img_el.asset_path) as im:
            out_im = im.convert("RGBA") if im.mode in ("RGBA", "LA", "P") else im.convert("RGB")
            out_im.save(dest_path, format="PNG")
        return dest_path

    if img_el.object_name:
        target = img_el.object_name.lstrip("/")
        try:
            with pikepdf.open(src_pdf_path, password=password or "") as pdf:
                pike_page = pdf.pages[page_index]
                xobj = _find_xobject_recursive(pike_page.get("/Resources"), target, set())
                if xobj is not None:
                    pimg = pikepdf.PdfImage(xobj)
                    pil_im = pimg.as_pil_image()
                    out_im = pil_im.convert("RGBA") if pil_im.mode in ("RGBA", "LA", "P") else pil_im.convert("RGB")
                    out_im.save(dest_path, format="PNG")
                    return dest_path
        except Exception:  # noqa: BLE001
            pass

    if render_fallback_fn is not None:
        png_bytes = render_fallback_fn(src_pdf_path, page_index, 3.0)
        with Image.open(io.BytesIO(png_bytes)) as page_im:
            pw, ph = page_im.size
            vw = max(1.0, page_geometry.visual_width)
            vh = max(1.0, page_geometry.visual_height)
            x0, y0, x1, y1 = img_el.bbox
            crop_box = (
                max(0, int(round((x0 / vw) * pw))),
                max(0, int(round((y0 / vh) * ph))),
                min(pw, max(1, int(round((x1 / vw) * pw)))),
                min(ph, max(1, int(round((y1 / vh) * ph)))),
            )
            cropped = page_im.crop(crop_box)
            cropped.save(dest_path, format="PNG")
            return dest_path

    raise PdfxError("INVALID_FILE", "Unable to extract source image bytes for copy.", status_code=400)


def apply_image_operation(
    page: PageIR,
    operation_type: str,
    image_id: Optional[str] = None,
    asset_path: Optional[Path] = None,
    bbox: Optional[BBox] = None,
    preserve_aspect_ratio: bool = True,
    crop_norm: Optional[Tuple[float, float, float, float]] = None,
) -> Tuple[Optional[ImageElement], str]:
    """Mutate page.images for insert/replace/move/resize/crop/delete with DPI & aspect checks."""
    if operation_type == "insert_image":
        if asset_path is None or not asset_path.exists():
            raise PdfxError("INVALID_FILE", "Image file is required for insert_image.", status_code=400)
        w_px, h_px, mode = _inspect_image_file(asset_path)
        target_box = bbox or (72.0, 120.0, 252.0, 120.0 + 180.0 * (h_px / max(1, w_px)))
        if preserve_aspect_ratio:
            req_w = max(16.0, target_box[2] - target_box[0])
            req_h = req_w * (h_px / max(1, w_px))
            target_box = (round(target_box[0], 2), round(target_box[1], 2), round(target_box[0] + req_w, 2), round(target_box[1] + req_h, 2))
        warnings: List[str] = []
        dpi = w_px / max(0.1, (target_box[2] - target_box[0]) / 72.0)
        if dpi < 100.0:
            warnings.append(f"Effective image resolution is low ({dpi:.0f} DPI).")
        el = ImageElement(
            id=f"{page.id}-img-{uuid.uuid4().hex[:6]}",
            page_id=page.id,
            source_type="reconstructed",
            editability="reconstructed_editable",
            bbox=target_box,
            raw_pdf_bbox=ir_bbox_to_pdf(target_box, page.geometry),
            width_px=w_px,
            height_px=h_px,
            colorspace=mode,
            asset_path=str(asset_path),
            preserve_aspect_ratio=preserve_aspect_ratio,
            confidence=ConfidenceScores(overall=1.0, text=1.0, geometry=1.0, font=1.0, reading_order=1.0),
            warnings=warnings,
        )
        page.images.append(el)
        return el, "image_insert"

    idx = next((i for i, im in enumerate(page.images) if im.id == image_id), None)
    if idx is None:
        raise PdfxError("ELEMENT_NOT_FOUND", f"Image '{image_id}' not found on page.", status_code=404)
    img_el = page.images[idx]
    if img_el.original_bbox is None:
        img_el.original_bbox = img_el.bbox

    if operation_type == "delete_image":
        # Record original object/bbox so exporter removes it cleanly
        page.images.pop(idx)
        return img_el, "image_delete"

    if operation_type == "replace_image":
        if asset_path is None or not asset_path.exists():
            raise PdfxError("INVALID_FILE", "Replacement image file is required.", status_code=400)
        w_px, h_px, mode = _inspect_image_file(asset_path)
        img_el.asset_path = str(asset_path)
        img_el.width_px = w_px
        img_el.height_px = h_px
        img_el.colorspace = mode
        img_el.source_type = "reconstructed"
        if preserve_aspect_ratio:
            box_w = max(16.0, img_el.bbox[2] - img_el.bbox[0])
            new_h = box_w * (h_px / max(1, w_px))
            img_el.bbox = (img_el.bbox[0], img_el.bbox[1], round(img_el.bbox[0] + box_w, 2), round(img_el.bbox[1] + new_h, 2))
            img_el.raw_pdf_bbox = ir_bbox_to_pdf(img_el.bbox, page.geometry)
        dpi = w_px / max(0.1, (img_el.bbox[2] - img_el.bbox[0]) / 72.0)
        img_el.warnings = [f"Replacement image resolution is low ({dpi:.0f} DPI)."] if dpi < 100.0 else []
        return img_el, "image_replace"

    if operation_type in ("move_image", "resize_image", "crop_image"):
        if bbox is not None:
            x0, y0, x1, y1 = bbox
            if preserve_aspect_ratio and operation_type == "resize_image":
                old_w = max(1.0, img_el.bbox[2] - img_el.bbox[0])
                old_h = max(1.0, img_el.bbox[3] - img_el.bbox[1])
                aspect = (img_el.width_px / img_el.height_px) if (img_el.width_px and img_el.height_px) else (old_w / old_h)
                new_w = max(16.0, x1 - x0)
                new_h = new_w / max(0.05, aspect)
                bbox = (round(x0, 2), round(y0, 2), round(x0 + new_w, 2), round(y0 + new_h, 2))
            img_el.bbox = (round(bbox[0], 2), round(bbox[1], 2), round(bbox[2], 2), round(bbox[3], 2))
            img_el.raw_pdf_bbox = ir_bbox_to_pdf(img_el.bbox, page.geometry)
        if crop_norm is not None:
            cx0, cy0, cx1, cy1 = crop_norm
            if not (0.0 <= cx0 < cx1 <= 1.0 and 0.0 <= cy0 < cy1 <= 1.0):
                raise PdfxError("INVALID_FILE", "Crop coordinates must be normalized in [0, 1].", status_code=400)
            img_el.crop_norm = (round(cx0, 3), round(cy0, 3), round(cx1, 3), round(cy1, 3))
        img_el.preserve_aspect_ratio = preserve_aspect_ratio
        img_el.source_type = "reconstructed"
        return img_el, operation_type

    raise PdfxError("INVALID_FILE", f"Unsupported image operation '{operation_type}'.", status_code=400)
