"""Unit tests for canonical PDF <-> IR <-> Viewport coordinate transformations."""

from __future__ import annotations

import pytest

from pdfx.geometry.transforms import (
    compute_visual_dimensions,
    ir_bbox_to_pdf,
    ir_bbox_to_viewport,
    ir_point_to_pdf,
    pdf_bbox_to_ir,
    pdf_point_to_ir,
    viewport_bbox_to_ir,
)
from pdfx.ir.models import PageGeometry


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize(
    "crop_box",
    [
        (0.0, 0.0, 612.0, 792.0),
        (36.0, 48.0, 576.0, 756.0),  # non-zero CropBox origin
    ],
)
def test_point_roundtrip_all_rotations_and_cropboxes(rotation: int, crop_box: tuple) -> None:
    vw, vh = compute_visual_dimensions(crop_box, rotation)
    geom = PageGeometry(
        media_box=(0.0, 0.0, 612.0, 792.0),
        crop_box=crop_box,
        rotation=rotation,  # type: ignore[arg-type]
        visual_width=vw,
        visual_height=vh,
    )
    sample_points = [
        (crop_box[0] + 10.0, crop_box[1] + 20.0),
        (crop_box[0] + 150.5, crop_box[1] + 400.25),
        (crop_box[2] - 25.0, crop_box[3] - 30.0),
    ]
    for px, py in sample_points:
        ix, iy = pdf_point_to_ir(px, py, geom)
        assert 0.0 <= ix <= vw
        assert 0.0 <= iy <= vh
        rx, ry = ir_point_to_pdf(ix, iy, geom)
        assert rx == pytest.approx(px, abs=1e-6)
        assert ry == pytest.approx(py, abs=1e-6)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_bbox_roundtrip_and_viewport_scaling(rotation: int) -> None:
    crop_box = (36.0, 36.0, 576.0, 756.0)
    vw, vh = compute_visual_dimensions(crop_box, rotation)
    geom = PageGeometry(
        media_box=(0.0, 0.0, 612.0, 792.0),
        crop_box=crop_box,
        rotation=rotation,  # type: ignore[arg-type]
        visual_width=vw,
        visual_height=vh,
    )
    pdf_box = (100.0, 200.0, 300.0, 240.0)
    ir_box = pdf_bbox_to_ir(pdf_box, geom)
    assert ir_box[0] < ir_box[2]
    assert ir_box[1] < ir_box[3]

    vp_box = ir_bbox_to_viewport(ir_box, scale=1.5)
    assert viewport_bbox_to_ir(vp_box, scale=1.5) == pytest.approx(ir_box, abs=1e-6)

    back_to_pdf = ir_bbox_to_pdf(ir_box, geom)
    assert back_to_pdf == pytest.approx(pdf_box, abs=1e-6)


def test_rotation_90_visual_dimensions() -> None:
    vw, vh = compute_visual_dimensions((36.0, 36.0, 576.0, 756.0), 90)
    assert vw == 720.0
    assert vh == 540.0
