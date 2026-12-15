"""PDFium-based page renderer and independent export validator (thread-safe)."""

from __future__ import annotations

import io
import threading
from pathlib import Path
from typing import List, Optional

import pypdfium2 as pdfium

from pdfx.adapters.interfaces import ValidationResult

# PDFium C++ internals are not safe for concurrent multi-threaded PdfDocument calls.
_PDFIUM_LOCK = threading.Lock()


class PyPdfiumRenderer:
    """Renders PDF pages to PNG bytes using PDFium."""

    def render_page_png(self, pdf_path: Path, page_index: int, scale: float = 0.35) -> bytes:
        with _PDFIUM_LOCK:
            doc = pdfium.PdfDocument(str(pdf_path))
            try:
                if page_index < 0 or page_index >= len(doc):
                    raise IndexError(f"Page index {page_index} out of range (0..{len(doc) - 1})")
                page = doc[page_index]
                try:
                    bitmap = page.render(scale=scale)
                    pil_image = bitmap.to_pil()
                    buf = io.BytesIO()
                    pil_image.save(buf, format="PNG")
                    return buf.getvalue()
                finally:
                    page.close()
            finally:
                doc.close()


class PyPdfiumValidator:
    """Independently reopens exported PDFs in PDFium to verify structure & extractable text."""

    def validate(self, pdf_path: Path, expected_page_count: Optional[int] = None) -> ValidationResult:
        errors: List[str] = []
        extracted: List[str] = []
        with _PDFIUM_LOCK:
            try:
                doc = pdfium.PdfDocument(str(pdf_path))
            except Exception as exc:  # noqa: BLE001
                return ValidationResult(valid=False, errors=[f"PDFium failed to open file: {exc}"])

            try:
                count = len(doc)
                if expected_page_count is not None and count != expected_page_count:
                    errors.append(f"Expected {expected_page_count} pages, got {count}")
                for idx in range(count):
                    page = doc[idx]
                    try:
                        tp = page.get_textpage()
                        try:
                            extracted.append(tp.get_text_range() or "")
                        finally:
                            tp.close()
                    finally:
                        page.close()
                return ValidationResult(
                    valid=len(errors) == 0,
                    page_count=count,
                    errors=errors,
                    extracted_text_by_page=extracted,
                )
            finally:
                doc.close()
