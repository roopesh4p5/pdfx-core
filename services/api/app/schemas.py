"""Typed Pydantic schemas for API v1 requests and responses."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Tuple
from pydantic import BaseModel, Field


class EditPayload(BaseModel):
    text: Optional[str] = None
    font_size: Optional[float] = Field(default=None, gt=4.0, le=200.0)
    fill_color: Optional[str] = None
    font_weight: Optional[Literal["normal", "bold"]] = None
    italic: Optional[bool] = None
    alignment: Optional[Literal["left", "center", "right"]] = None
    line_height: Optional[float] = Field(default=None, gt=4.0, le=300.0)
    bbox: Optional[Tuple[float, float, float, float]] = None
    row_index: Optional[int] = None
    col_index: Optional[int] = None
    has_header_row: Optional[bool] = None
    asset_name: Optional[str] = None
    preserve_aspect_ratio: bool = True
    crop_norm: Optional[Tuple[float, float, float, float]] = None
    scope: Literal["box", "content"] = "box"


class EditOptions(BaseModel):
    allow_local_reflow: bool = True
    allow_page_reconstruction: bool = True
    preserve_style: bool = True
    force: bool = False


OperationType = Literal[
    "replace_text",
    "insert_text",
    "delete_element",
    "update_text_style",
    "move_element",
    "resize_element",
    "insert_page",
    "delete_page",
    "insert_table",
    "edit_table_cell",
    "insert_table_row",
    "delete_table_row",
    "insert_table_column",
    "delete_table_column",
    "move_table",
    "resize_table",
    "insert_image",
    "replace_image",
    "move_image",
    "resize_image",
    "crop_image",
    "delete_image",
]


class EditOperationRequest(BaseModel):
    operation_id: str
    base_document_version: int
    page_index: int = 0
    target_element_id: Optional[str] = None
    operation_type: OperationType
    payload: EditPayload = Field(default_factory=EditPayload)
    options: EditOptions = Field(default_factory=EditOptions)


class EditOperationResponse(BaseModel):
    operation_id: str
    status: Literal["committed"] = "committed"
    document_version: int
    element_id: Optional[str] = None
    layout_strategy: str
    affected_pages: List[int] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    can_undo: bool
    can_redo: bool


class UnlockRequest(BaseModel):
    password: str


class OcrRequest(BaseModel):
    page_index: Optional[int] = None
    dpi: int = Field(default=200, ge=100, le=400)
    languages: Optional[List[str]] = None


class RollbackRequest(BaseModel):
    target_version: int


class ExportResponse(BaseModel):
    export_id: str
    document_id: str
    document_version: int
    valid: bool
    page_count: int
    sha256: str
    download_url: str
    warnings: List[str] = Field(default_factory=list)


class DocumentListItem(BaseModel):
    id: str
    file_name: str
    file_size_bytes: int
    page_count: int
    current_version: int
    analysis_status: str
    locked: bool = False
    created_at: str
    warnings: List[str] = Field(default_factory=list)
    can_undo: bool = False
    can_redo: bool = False
    operations_count: int = 0
    last_export: Optional[Dict[str, Any]] = None


class CopyElementRequest(BaseModel):
    document_id: str
    page_index: int = Field(default=0, ge=0)
    element_id: str
    copy_scope: Literal["box", "content"] = "box"


class PasteElementRequest(BaseModel):
    operation_id: str
    base_document_version: int
    page_index: int = Field(default=0, ge=0)
    x: Optional[float] = None
    y: Optional[float] = None
