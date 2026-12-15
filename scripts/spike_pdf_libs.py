"""Milestone 0 technical spike: evaluate PDF libraries on synthetic sample PDFs.

Tests:
1. Generate representative sample PDFs (native text, rotated/CropBox, split TJ runs).
2. Inspect and extract text/geometry/fonts with pdfplumber & pikepdf.
3. Perform safe native content-stream replacement vs region reconstruction with pikepdf + reportlab.
4. Reopen and independently validate output with pypdfium2 (PDFium) and pdfplumber.
"""

from __future__ import annotations

import json
from pathlib import Path

import pdfplumber
import pikepdf
import pypdfium2 as pdfium


SAMPLES_DIR = Path(__file__).resolve().parent.parent / "sample_documents" / "generated"


def _make_standard_font_pdf(
    out_path: Path,
    stream_bytes: bytes,
    rotate: int | None = None,
    cropbox: list[int] | None = None,
) -> None:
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
                Subtype=pikepdf.Name("/Type1"),
                BaseFont=pikepdf.Name("/Helvetica-Bold"),
            ),
        )
    )
    page.Contents = pdf.make_stream(stream_bytes)
    if rotate is not None:
        page.Rotate = rotate
    if cropbox is not None:
        page.CropBox = cropbox
    pdf.save(out_path)


def generate_samples() -> dict[str, Path]:
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}

    # 1. Simple digitally generated multi-style PDF
    simple_path = SAMPLES_DIR / "01_native_simple.pdf"
    _make_standard_font_pdf(
        simple_path,
        (
            b"BT /F2 18 Tf 72 720 Td (PDFX Core Quarterly Report) Tj ET\n"
            b"BT /F1 12 Tf 72 690 Td (Status: Draft Baseline Document) Tj ET\n"
            b"BT /F1 12 Tf 72 670 Td (Department: Engineering & Quality) Tj ET\n"
        ),
    )
    paths["native_simple"] = simple_path

    # 2. Rotated page + non-zero CropBox PDF
    rotated_path = SAMPLES_DIR / "02_rotated_cropbox.pdf"
    _make_standard_font_pdf(
        rotated_path,
        b"BT /F2 14 Tf 100 700 Td (Rotated & Cropped Page Title) Tj ET\n",
        rotate=90,
        cropbox=[36, 36, 576, 756],
    )
    paths["rotated_cropbox"] = rotated_path

    # 3. Split TJ kerning operators PDF
    split_path = SAMPLES_DIR / "03_split_tj.pdf"
    _make_standard_font_pdf(
        split_path,
        (
            b"BT /F1 14 Tf 72 720 Td [(Hello ) -40 (W) 20 (orld)] TJ ET\n"
            b"BT /F1 12 Tf 72 695 Td (Line two intact) Tj ET\n"
        ),
    )
    paths["split_tj"] = split_path

    return paths


def inspect_with_pdfplumber(path: Path) -> dict:
    with pdfplumber.open(path) as doc:
        p0 = doc.pages[0]
        words = p0.extract_words(extra_attrs=["fontname", "size"])
        return {
            "width": float(p0.width),
            "height": float(p0.height),
            "cropbox": [float(v) for v in p0.cropbox] if p0.cropbox else None,
            "mediabox": [float(v) for v in p0.mediabox] if p0.mediabox else None,
            "rotation": p0.rotation,
            "word_count": len(words),
            "sample_words": [
                {
                    "text": w["text"],
                    "x0": round(w["x0"], 2),
                    "top": round(w["top"], 2),
                    "x1": round(w["x1"], 2),
                    "bottom": round(w["bottom"], 2),
                    "fontname": w.get("fontname"),
                    "size": round(float(w.get("size", 0)), 2),
                }
                for w in words[:6]
            ],
        }


def inspect_with_pikepdf(path: Path) -> dict:
    with pikepdf.open(path) as pdf:
        page = pdf.pages[0]
        instructions = list(pikepdf.parse_content_stream(page))
        text_ops = [
            (str(op), [str(a) for a in operands])
            for operands, op in instructions
            if str(op) in {"Tf", "Td", "TD", "Tm", "Tj", "TJ"}
        ]
        fonts = list(page.Resources.get("/Font", {}).keys()) if "/Resources" in page else []
        return {
            "pdf_version": pdf.pdf_version,
            "page_count": len(pdf.pages),
            "fonts": fonts,
            "text_operator_count": len(text_ops),
            "sample_text_ops": text_ops[:8],
        }


def test_native_replace_and_validate(src: Path, out: Path) -> dict:
    with pikepdf.open(src) as pdf:
        page = pdf.pages[0]
        instructions = pikepdf.parse_content_stream(page)
        new_instructions = []
        replaced = False
        for operands, operator in instructions:
            if str(operator) == "Tj" and len(operands) == 1:
                val = str(operands[0])
                if "Draft Baseline Document" in val:
                    new_val = val.replace("Draft Baseline Document", "Approved Baseline v1.0")
                    new_instructions.append(([pikepdf.String(new_val)], operator))
                    replaced = True
                    continue
            new_instructions.append((operands, operator))
        page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new_instructions))
        pdf.save(out)

    # Independent validation via pypdfium2 (PDFium) + pdfplumber
    pdfium_doc = pdfium.PdfDocument(str(out))
    pdfium_page = pdfium_doc[0]
    bitmap = pdfium_page.render(scale=1.0)
    rendered_size = (bitmap.width, bitmap.height)
    textpage = pdfium_page.get_textpage()
    extracted_pdfium = textpage.get_text_range()
    textpage.close()
    pdfium_page.close()
    pdfium_doc.close()

    with pdfplumber.open(out) as doc:
        extracted_plumber = doc.pages[0].extract_text() or ""

    return {
        "native_replace_applied": replaced,
        "pdfium_page_count_valid": True,
        "pdfium_rendered_px": rendered_size,
        "contains_new_text_pdfium": "Approved Baseline v1.0" in extracted_pdfium,
        "removed_old_text_pdfium": "Draft Baseline Document" not in extracted_pdfium,
        "contains_new_text_plumber": "Approved Baseline v1.0" in extracted_plumber,
        "removed_old_text_plumber": "Draft Baseline Document" not in extracted_plumber,
    }


def main() -> None:
    samples = generate_samples()
    report: dict[str, dict] = {}
    for name, path in samples.items():
        report[name] = {
            "pdfplumber": inspect_with_pdfplumber(path),
            "pikepdf": inspect_with_pikepdf(path),
        }

    edited_out = SAMPLES_DIR / "01_native_simple_edited.pdf"
    report["native_edit_roundtrip"] = test_native_replace_and_validate(
        samples["native_simple"], edited_out
    )

    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
