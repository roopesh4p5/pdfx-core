"""Comprehensive tests for Milestones 5 (OCR), 6 (Pagination/Reflow), 7 (Tables), and 8 (Images/Links)."""

from __future__ import annotations

from pathlib import Path

import pikepdf
import pypdfium2 as pdfium
import pytest
from PIL import Image, ImageDraw, ImageFont

from pdfx.adapters.hybrid_parser import HybridPdfParser
from pdfx.editing.text_editor import apply_edit_to_ir, export_pdf_from_ir
from pdfx.exceptions import PdfxError
from pdfx.layout.pagination import delete_page_safely
from pdfx.ocr.engine import OcrObservation, run_ocr_on_page


def _make_multipage_with_hf(path: Path) -> None:
    pdf = pikepdf.Pdf.new()
    for p_num in (1, 2):
        page = pdf.add_blank_page(page_size=(612, 792))
        page.Resources = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(
                F1=pikepdf.Dictionary(
                    Type=pikepdf.Name.Font,
                    Subtype=pikepdf.Name.Type1,
                    BaseFont=pikepdf.Name.Helvetica,
                )
            )
        )
        page.Contents = pdf.make_stream(
            (
                f"BT /F1 10 Tf 72 755 Td (CONFIDENTIAL HEADER) Tj ET\n"
                f"BT /F1 12 Tf 72 100 Td (Body paragraph near bottom) Tj ET\n"
                f"BT /F1 10 Tf 72 40 Td (Page {p_num} of 2) Tj ET\n"
            ).encode("latin-1")
        )
    pdf.save(path)


def _make_scanned_pdf(path: Path, tmp_dir: Path) -> None:
    img_path = tmp_dir / "scan_page.png"
    im = Image.new("RGB", (900, 300), color=(255, 255, 255))
    draw = ImageDraw.Draw(im)
    font = ImageFont.load_default(size=36)
    draw.text((60, 110), "INVOICE TOTAL 1250 USD", fill=(0, 0, 0), font=font)
    im.save(img_path, format="PNG")

    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    xobj = pdf.make_stream(im.tobytes())
    xobj[pikepdf.Name.Type] = pikepdf.Name.XObject
    xobj[pikepdf.Name.Subtype] = pikepdf.Name.Image
    xobj[pikepdf.Name.Width] = im.width
    xobj[pikepdf.Name.Height] = im.height
    xobj[pikepdf.Name.ColorSpace] = pikepdf.Name.DeviceRGB
    xobj[pikepdf.Name.BitsPerComponent] = 8
    page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im1=pdf.make_indirect(xobj)))
    page.Contents = pdf.make_stream(b"q 500 0 0 187.5 56 500 cm /Im1 Do Q")
    pdf.save(path)


def _make_table_and_link_pdf(path: Path) -> None:
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    page.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(
            F1=pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name.Helvetica,
            )
        )
    )
    # 2x2 bordered table + heading
    ops = [
        "BT /F1 14 Tf 72 720 Td (Summary Table) Tj ET",
        # Outer & inner grid lines from x=72..372, y=540..640
        "0.8 w 72 540 300 100 re S",
        "72 590 m 372 590 l S",
        "222 540 m 222 640 l S",
        "BT /F1 11 Tf 82 610 Td (Item) Tj ET",
        "BT /F1 11 Tf 232 610 Td (Amount) Tj ET",
        "BT /F1 11 Tf 82 560 Td (Hosting) Tj ET",
        "BT /F1 11 Tf 232 560 Td (100) Tj ET",
    ]
    page.Contents = pdf.make_stream("\n".join(ops).encode("latin-1"))
    page.Annots = pikepdf.Array([
        pikepdf.Dictionary(
            Type=pikepdf.Name.Annot,
            Subtype=pikepdf.Name.Link,
            Rect=[72, 700, 220, 735],
            A=pikepdf.Dictionary(S=pikepdf.Name.URI, URI="https://example.org/docs"),
        )
    ])
    pdf.save(path)


class _StubOcrAdapter:
    def recognize(self, image_path: Path, languages=None):  # type: ignore[no-untyped-def]
        return [
            OcrObservation(
                text="INVOICE TOTAL 1250 USD",
                bbox_norm=(0.08, 0.16, 0.72, 0.24),
                confidence=0.64,  # intentionally < 0.78 to test low-confidence warning
            ),
            OcrObservation(
                text="UNEDITED SCAN LINE",
                bbox_norm=(0.08, 0.30, 0.65, 0.36),
                confidence=0.95,
            ),
        ]


def test_milestone5_ocr_scan_recognition_edit_and_export(tmp_path: Path) -> None:
    pdf_path = tmp_path / "scan.pdf"
    out_path = tmp_path / "scan_edited.pdf"
    _make_scanned_pdf(pdf_path, tmp_path)

    parser = HybridPdfParser()
    orig_ir = parser.extract_document_ir(pdf_path, "scan1", "a1", "sha")
    assert orig_ir.pages[0].page_class == "scanned_image"

    ocr_ir = orig_ir.model_copy(deep=True)
    run_ocr_on_page(pdf_path, ocr_ir.pages[0], dpi=200, adapter=_StubOcrAdapter())
    assert ocr_ir.pages[0].ocr_completed is True
    ocr_blocks = [b for b in ocr_ir.pages[0].text_blocks if b.source_type == "ocr"]
    assert len(ocr_blocks) == 2
    assert ocr_blocks[0].editability == "ocr_editable"
    assert any("Low OCR confidence" in w for w in ocr_blocks[0].warnings)

    target = ocr_blocks[0]
    work_ir, _ = apply_edit_to_ir(
        ocr_ir,
        page_index=0,
        element_id=target.id,
        operation_type="replace_text",
        new_text="INVOICE TOTAL 1500 USD",
    )
    assert len(work_ir.pages[0].ocr_masked_boxes) == 1
    res = export_pdf_from_ir(pdf_path, orig_ir, work_ir, out_path)
    assert res["valid"] is True

    doc = pdfium.PdfDocument(str(out_path))
    tp = doc[0].get_textpage()
    txt = " ".join(tp.get_text_range().split())
    tp.close()
    doc.close()
    assert "INVOICE TOTAL 1500 USD" in txt
    assert "UNEDITED SCAN LINE" not in txt


def test_milestone6_header_footer_pagination_and_blank_guard(tmp_path: Path) -> None:
    pdf_path = tmp_path / "hf.pdf"
    out_path = tmp_path / "hf_paginated.pdf"
    _make_multipage_with_hf(pdf_path)

    parser = HybridPdfParser()
    orig_ir = parser.extract_document_ir(pdf_path, "hf1", "a2", "sha")
    assert orig_ir.document.page_number_pattern == "page_x_of_y"
    assert any(b.role == "header" for b in orig_ir.pages[0].text_blocks)
    assert any(b.role == "page_number" for b in orig_ir.pages[0].text_blocks)

    # Grow bottom paragraph across 10 lines -> triggers continuation page 3!
    body = next(b for b in orig_ir.pages[1].text_blocks if "Body paragraph" in b.content)
    long_text = "\n".join(f"Overflow line number {i} extending past footer margin." for i in range(1, 12))
    work_ir, info = apply_edit_to_ir(
        orig_ir,
        page_index=1,
        element_id=body.id,
        operation_type="replace_text",
        new_text=long_text,
    )
    assert work_ir.document.page_count == 3
    assert info["layout_strategy"] == "page_pagination"
    assert any("Page 3 of 3" in b.content for b in work_ir.pages[2].text_blocks)

    res = export_pdf_from_ir(pdf_path, orig_ir, work_ir, out_path)
    assert res["valid"] is True
    assert res["page_count"] == 3

    # Safe page delete guard requires confirmation for pages with content
    try:
        delete_page_safely(work_ir, 0, force=False)
        assert False, "Expected confirmation error"
    except PdfxError as exc:
        assert exc.details.get("requires_confirmation") is True

    delete_page_safely(work_ir, 2, force=True)
    assert work_ir.document.page_count == 2


def test_milestone7_and_8_tables_images_and_links(tmp_path: Path) -> None:
    pdf_path = tmp_path / "tbl_lnk.pdf"
    out_path = tmp_path / "tbl_lnk_out.pdf"
    logo_path = tmp_path / "logo.png"
    _make_table_and_link_pdf(pdf_path)

    # Create RGBA PNG with transparency
    im = Image.new("RGBA", (120, 60), color=(14, 165, 233, 200))
    im.save(logo_path, format="PNG")

    parser = HybridPdfParser()
    orig_ir = parser.extract_document_ir(pdf_path, "tl1", "a3", "sha")
    assert len(orig_ir.pages[0].tables) == 1
    assert len(orig_ir.pages[0].links) == 1
    assert orig_ir.pages[0].links[0].uri == "https://example.org/docs"

    tbl = orig_ir.pages[0].tables[0]
    work_ir, _ = apply_edit_to_ir(
        orig_ir,
        page_index=0,
        element_id=tbl.id,
        operation_type="edit_table_cell",
        row_index=1,
        col_index=1,
        new_text="250",
    )
    work_ir, _ = apply_edit_to_ir(
        work_ir,
        page_index=0,
        element_id=tbl.id,
        operation_type="insert_table_row",
        row_index=2,
    )
    work_ir, _ = apply_edit_to_ir(
        work_ir,
        page_index=0,
        element_id=tbl.id,
        operation_type="edit_table_cell",
        row_index=2,
        col_index=0,
        new_text="Storage",
    )
    work_ir, _ = apply_edit_to_ir(
        work_ir,
        page_index=0,
        element_id=None,
        operation_type="insert_image",
        asset_path=logo_path,
        bbox=(400.0, 100.0, 520.0, 160.0),
        preserve_aspect_ratio=True,
    )
    img_id = work_ir.pages[0].images[0].id
    work_ir, _ = apply_edit_to_ir(
        work_ir,
        page_index=0,
        element_id=img_id,
        operation_type="resize_image",
        bbox=(400.0, 100.0, 480.0, 200.0),
        preserve_aspect_ratio=True,
        crop_norm=(0.0, 0.0, 0.8, 1.0),
    )
    # Aspect ratio 120:60 (2:1) enforced on width 80 -> height 40
    assert work_ir.pages[0].images[0].bbox == (400.0, 100.0, 480.0, 140.0)

    res = export_pdf_from_ir(pdf_path, orig_ir, work_ir, out_path)
    assert res["valid"] is True

    # Test table move, resize, and auto-fitting column insert
    work_ir2, _ = apply_edit_to_ir(
        work_ir,
        page_index=0,
        element_id=tbl.id,
        operation_type="insert_table_column",
        col_index=1,
    )
    moved_tbl = work_ir2.pages[0].tables[0]
    assert moved_tbl.bbox[2] <= work_ir2.pages[0].geometry.visual_width - 18.0
    work_ir3, _ = apply_edit_to_ir(
        work_ir2,
        page_index=0,
        element_id=tbl.id,
        operation_type="resize_table",
        bbox=(80.0, 200.0, 420.0, 320.0),
    )
    assert work_ir3.pages[0].tables[0].bbox[0] == 80.0
    assert sum(work_ir3.pages[0].tables[0].col_widths) == pytest.approx(340.0, abs=1.0)

    # Verify table edits, image XObject, and preserved link annotation in exported PDF
    with pikepdf.open(out_path) as exported:
        p0 = exported.pages[0]
        assert len(p0.Annots) == 1
        assert str(p0.Annots[0]["/A"]["/URI"]) == "https://example.org/docs"
        assert len(p0.Resources.get("/XObject", {})) >= 1

    doc = pdfium.PdfDocument(str(out_path))
    tp = doc[0].get_textpage()
    txt = tp.get_text_range()
    tp.close()
    doc.close()
    assert "Storage" in txt
    assert "250" in txt
