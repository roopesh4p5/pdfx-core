"""Adapter protocols separating PDFX Core domain logic from concrete PDF libraries."""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Protocol

from pdfx.ir.models import DocumentMetadata, PageIR


class ParserAdapter(Protocol):
    """Extracts document metadata and per-page IR from a PDF file."""

    def inspect_document(self, pdf_path: Path, doc_id: str, original_asset_id: str, sha256: str) -> DocumentMetadata:
        ...

    def extract_pages(self, pdf_path: Path, doc_id: str) -> List[PageIR]:
        ...


class RendererAdapter(Protocol):
    """Rasterizes PDF pages to PNG bytes for thumbnails, previews, and visual checks."""

    def render_page_png(self, pdf_path: Path, page_index: int, scale: float = 0.35) -> bytes:
        ...


class ValidationResult:
    def __init__(
        self,
        valid: bool,
        page_count: Optional[int] = None,
        errors: Optional[List[str]] = None,
        extracted_text_by_page: Optional[List[str]] = None,
    ) -> None:
        self.valid = valid
        self.page_count = page_count
        self.errors = errors or []
        self.extracted_text_by_page = extracted_text_by_page or []


class ValidatorAdapter(Protocol):
    """Independently reopens and validates a generated PDF."""

    def validate(self, pdf_path: Path, expected_page_count: Optional[int] = None) -> ValidationResult:
        ...
