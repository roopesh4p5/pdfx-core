"""Canonical Intermediate Representation (IR) v1.0 models."""

from __future__ import annotations

from typing import List, Literal, Optional, Tuple
from pydantic import BaseModel, Field


BBox = Tuple[float, float, float, float]


class PageGeometry(BaseModel):
    """Page box and rotation metadata in PDF points."""

    media_box: BBox
    crop_box: BBox
    bleed_box: Optional[BBox] = None
    trim_box: Optional[BBox] = None
    art_box: Optional[BBox] = None
    rotation: Literal[0, 90, 180, 270] = 0
    user_unit: float = 1.0
    visual_width: float
    visual_height: float


class ConfidenceScores(BaseModel):
    """Separate confidence dimensions rather than one opaque number."""

    overall: float = Field(ge=0.0, le=1.0)
    text: float = Field(ge=0.0, le=1.0)
    geometry: float = Field(ge=0.0, le=1.0)
    font: float = Field(ge=0.0, le=1.0)
    reading_order: float = Field(ge=0.0, le=1.0)


class SourceMapping(BaseModel):
    """Link back to original PDF objects/operators when available."""

    object_id: Optional[str] = None
    content_stream_index: Optional[int] = None
    operator_range: Optional[Tuple[int, int]] = None
    font_resource: Optional[str] = None


class ExtractedTextStyle(BaseModel):
    """Properties directly observed from the PDF content stream / font dictionary."""

    font_resource: Optional[str] = None
    font_name: Optional[str] = None
    is_embedded: Optional[bool] = None
    is_subset: Optional[bool] = None
    encoding: Optional[str] = None
    font_size: Optional[float] = None
    font_weight: Literal["normal", "bold", "unknown"] = "unknown"
    italic: Optional[bool] = None
    fill_color: Optional[str] = None
    stroke_color: Optional[str] = None
    rendering_mode: Optional[int] = None
    char_spacing: Optional[float] = None
    word_spacing: Optional[float] = None
    horizontal_scaling: Optional[float] = None
    leading: Optional[float] = None
    text_rise: Optional[float] = None
    opacity: Optional[float] = None


class InferredTextStyle(BaseModel):
    """Heuristic / layout-inferred style properties kept distinct from extracted facts."""

    font_family_fallback: Optional[str] = None
    alignment: Literal["left", "center", "right", "justify", "unknown"] = "unknown"
    line_height: Optional[float] = None


class TextStyle(BaseModel):
    extracted: ExtractedTextStyle = Field(default_factory=ExtractedTextStyle)
    inferred: InferredTextStyle = Field(default_factory=InferredTextStyle)


Editability = Literal[
    "native_editable",
    "reconstructed_editable",
    "ocr_editable",
    "limited",
    "unsupported",
]

SourceType = Literal["native_pdf", "inferred", "ocr", "reconstructed"]
LayoutPolicy = Literal["fixed", "flexible", "flow", "protected", "repeated"]


class TextSpan(BaseModel):
    id: str
    text: str
    bbox: BBox
    raw_pdf_bbox: BBox
    baseline_y: float
    style: TextStyle
    source_mapping: SourceMapping = Field(default_factory=SourceMapping)


class TextLine(BaseModel):
    id: str
    text: str
    bbox: BBox
    raw_pdf_bbox: BBox
    baseline_y: float
    spans: List[TextSpan] = Field(default_factory=list)


class TextBlockElement(BaseModel):
    id: str
    type: Literal["text_block"] = "text_block"
    page_id: str
    source_type: SourceType = "native_pdf"
    editability: Editability = "native_editable"
    editability_reason: Optional[str] = None
    layout_policy: LayoutPolicy = "flow"
    bbox: BBox
    raw_pdf_bbox: BBox
    content: str
    lines: List[TextLine] = Field(default_factory=list)
    style: TextStyle = Field(default_factory=TextStyle)
    source_mapping: SourceMapping = Field(default_factory=SourceMapping)
    confidence: ConfidenceScores
    warnings: List[str] = Field(default_factory=list)


class ImageElement(BaseModel):
    id: str
    type: Literal["image"] = "image"
    page_id: str
    source_type: SourceType = "native_pdf"
    editability: Editability = "limited"
    editability_reason: Optional[str] = "Image manipulation planned in Milestone 8."
    layout_policy: LayoutPolicy = "fixed"
    bbox: BBox
    raw_pdf_bbox: BBox
    width_px: Optional[int] = None
    height_px: Optional[int] = None
    colorspace: Optional[str] = None
    object_name: Optional[str] = None
    confidence: ConfidenceScores
    warnings: List[str] = Field(default_factory=list)


PageClass = Literal[
    "native_text",
    "scanned_image",
    "mixed",
    "vector_outline",
    "unknown",
]


class PageIR(BaseModel):
    id: str
    index: int
    displayed_page_number: Optional[str] = None
    page_class: PageClass = "unknown"
    geometry: PageGeometry
    text_blocks: List[TextBlockElement] = Field(default_factory=list)
    images: List[ImageElement] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class DocumentMetadata(BaseModel):
    id: str
    original_asset_id: str
    original_sha256: str
    file_name: str
    file_size_bytes: int
    page_count: int
    pdf_version: Optional[str] = None
    is_encrypted: bool = False
    has_digital_signatures: bool = False
    has_acroform: bool = False
    document_version: int = 1
    analysis_status: Literal["pending", "completed", "failed"] = "pending"
    warnings: List[str] = Field(default_factory=list)


class DocumentIR(BaseModel):
    schema_version: str = "1.0"
    document: DocumentMetadata
    pages: List[PageIR] = Field(default_factory=list)
