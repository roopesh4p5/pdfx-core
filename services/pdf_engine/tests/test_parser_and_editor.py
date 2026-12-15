"""Integration tests for HybridPdfParser, text editing, and independent export validation."""

from __future__ import annotations

from pathlib import Path

import pikepdf
import pypdfium2 as pdfium

from pdfx.adapters.hybrid_parser import HybridPdfParser
from pdfx.editing.text_editor import apply_text_edit_to_ir, export_pdf_from_ir
from pdfx.ir.models import DocumentIR


def _create_sample_pdf(path: Path, rotate: int = 0) -> None:
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    page.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(
            F1=pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name.Helvetica,
            ),
            F2=pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name("/Helvetica-Bold"),
            ),
        )
    )
    page.Contents = pdf.make_stream(
        b"BT /F2 18 Tf 72 720 Td (Quarterly Engineering Summary) Tj ET\n"
        b"BT /F1 12 Tf 72 690 Td (Draft status pending approval) Tj ET\n"
    )
    if rotate:
        page.Rotate = rotate
    pdf.save(path)


def test_parse_rotated_font_size_preserved(tmp_path: Path) -> None:
    pdf_path = tmp_path / "rot90.pdf"
    _create_sample_pdf(pdf_path, rotate=90)

    parser = HybridPdfParser()
    meta = parser.inspect_document(pdf_path, "doc1", "asset1", "deadbeef")
    pages = parser.extract_pages(pdf_path, "doc1")

    assert meta.page_count == 1
    assert pages[0].geometry.rotation == 90
    assert pages[0].geometry.visual_width == 792.0
    assert pages[0].geometry.visual_height == 612.0
    assert len(pages[0].text_blocks) >= 2
    sizes = sorted(b.style.extracted.font_size for b in pages[0].text_blocks if b.style.extracted.font_size)
    assert sizes == [12.0, 18.0]


def test_native_replace_and_validated_export(tmp_path: Path) -> None:
    pdf_path = tmp_path / "orig.pdf"
    export_path = tmp_path / "exported.pdf"
    _create_sample_pdf(pdf_path, rotate=0)

    parser = HybridPdfParser()
    meta = parser.inspect_document(pdf_path, "doc2", "asset2", "abc")
    pages = parser.extract_pages(pdf_path, "doc2")
    orig_ir = DocumentIR(document=meta, pages=pages)

    target = next(b for b in orig_ir.pages[0].text_blocks if "Draft status" in b.content)
    work_ir, info = apply_text_edit_to_ir(
        orig_ir,
        page_index=0,
        element_id=target.id,
        operation_type="replace_text",
        new_text="Final approved v1.0",
    )
    assert info["layout_strategy"] == "native_in_place"

    res = export_pdf_from_ir(pdf_path, orig_ir, work_ir, export_path)
    assert res["valid"] is True

    # Confirm via independent PDFium extraction that old text is gone and new text exists
    doc = pdfium.PdfDocument(str(export_path))
    tp = doc[0].get_textpage()
    text = tp.get_text_range()
    tp.close()
    doc.close()
    assert "Final approved v1.0" in text
    assert "Draft status pending approval" not in text


def test_insert_delete_and_local_reflow_export(tmp_path: Path) -> None:
    pdf_path = tmp_path / "orig2.pdf"
    export_path = tmp_path / "exported2.pdf"
    _create_sample_pdf(pdf_path, rotate=0)

    parser = HybridPdfParser()
    meta = parser.inspect_document(pdf_path, "doc3", "asset3", "abc")
    pages = parser.extract_pages(pdf_path, "doc3")
    orig_ir = DocumentIR(document=meta, pages=pages)

    # Delete the Draft status block
    draft_block = next(b for b in orig_ir.pages[0].text_blocks if "Draft status" in b.content)
    ir_after_del, _ = apply_text_edit_to_ir(
        orig_ir,
        page_index=0,
        element_id=draft_block.id,
        operation_type="delete_element",
    )

    # Insert a long wrapping text block (triggers wrap_text_to_width)
    ir_after_ins, ins_info = apply_text_edit_to_ir(
        ir_after_del,
        page_index=0,
        element_id=None,
        operation_type="insert_text",
        new_text="Inserted paragraph that should wrap cleanly onto multiple lines inside the constrained box.",
        font_size=12.0,
        fill_color="#1d4ed8",
        font_weight="bold",
        bbox=(72.0, 200.0, 250.0, 260.0),
    )
    assert ins_info["layout_strategy"] == "insert"

    res = export_pdf_from_ir(pdf_path, orig_ir, ir_after_ins, export_path)
    assert res["valid"] is True

    doc = pdfium.PdfDocument(str(export_path))
    tp = doc[0].get_textpage()
    text = tp.get_text_range()
    tp.close()
    doc.close()
    assert "Draft status pending approval" not in text
    assert "Inserted paragraph" in text
    assert "Quarterly Engineering Summary" in text

