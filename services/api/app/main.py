"""FastAPI application for PDFX Core local prototype."""

from __future__ import annotations

import hashlib
import os
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from pdfx.adapters.hybrid_parser import HybridPdfParser
from pdfx.adapters.pypdfium_renderer import PyPdfiumRenderer
from pdfx.editing.text_editor import apply_edit_to_ir, export_pdf_from_ir, paste_element_to_ir
from pdfx.exceptions import PdfxError
from pdfx.images.editor import extract_element_image_png
from pdfx.ir.models import DocumentIR, DocumentMetadata
from pdfx.ocr.engine import run_ocr_on_page

from app.schemas import (
    CopyElementRequest,
    DocumentListItem,
    EditOperationRequest,
    EditOperationResponse,
    ExportResponse,
    OcrRequest,
    PasteElementRequest,
    RollbackRequest,
    UnlockRequest,
)
from app.storage import LocalDocumentStore


MAX_UPLOAD_BYTES = int(os.environ.get("PDFX_MAX_UPLOAD_BYTES", 50 * 1024 * 1024))
MAX_PAGE_COUNT = int(os.environ.get("PDFX_MAX_PAGES", 200))

app = FastAPI(title="PDFX Core Prototype API", version="0.2.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_store() -> LocalDocumentStore:
    return LocalDocumentStore()


parser = HybridPdfParser()
renderer = PyPdfiumRenderer()


@app.middleware("http")
async def attach_request_id(request: Request, call_next: Any) -> Response:
    req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    request.state.request_id = req_id
    response = await call_next(request)
    response.headers["X-Request-ID"] = req_id
    return response


@app.exception_handler(PdfxError)
async def pdfx_error_handler(request: Request, exc: PdfxError) -> JSONResponse:
    req_id = getattr(request.state, "request_id", uuid.uuid4().hex[:12])
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "code": exc.code,
                "message": exc.message,
                "request_id": req_id,
                "details": exc.details,
            }
        },
    )


@app.get("/api/v1/health")
def health() -> Dict[str, str]:
    return {"status": "ok", "mode": "prototype"}


@app.post("/api/v1/documents")
async def upload_document(
    file: UploadFile = File(...),
    password: Optional[str] = Form(default=None),
) -> Dict[str, Any]:
    raw_bytes = await file.read()
    if len(raw_bytes) == 0:
        raise PdfxError("INVALID_FILE", "Uploaded file is empty.", status_code=400)
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise PdfxError(
            "PROCESSING_LIMIT_EXCEEDED",
            f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB prototype limit.",
            status_code=413,
        )
    if not raw_bytes[:1024].lstrip().startswith(b"%PDF-"):
        raise PdfxError("INVALID_FILE", "File signature does not match %PDF-.", status_code=400)

    store = get_store()
    meta = store.create_document_workspace(file.filename or "document.pdf", raw_bytes)
    orig_path = store.original_pdf_path(meta["id"])

    try:
        doc_ir = parser.extract_document_ir(
            orig_path,
            doc_id=meta["id"],
            original_asset_id=meta["original_asset_id"],
            sha256=meta["original_sha256"],
            password=password,
        )
        doc_ir.document.file_name = meta["file_name"]
        if doc_ir.document.page_count > MAX_PAGE_COUNT:
            raise PdfxError(
                "PROCESSING_LIMIT_EXCEEDED",
                f"Document has {doc_ir.document.page_count} pages (limit {MAX_PAGE_COUNT}).",
                status_code=413,
            )
        if password:
            meta["password"] = password
            store.update_meta(meta["id"], meta)
        store.save_ir_version(meta["id"], 1, doc_ir)
        return {
            "id": meta["id"],
            "file_name": doc_ir.document.file_name,
            "file_size_bytes": doc_ir.document.file_size_bytes,
            "page_count": doc_ir.document.page_count,
            "current_version": 1,
            "locked": False,
            "analysis_status": doc_ir.document.analysis_status,
            "warnings": doc_ir.document.warnings,
        }
    except PdfxError as exc:
        if exc.code == "PDF_PASSWORD_REQUIRED":
            # Keep workspace locked so user can unlock via /unlock endpoint
            locked_meta = DocumentMetadata(
                id=meta["id"],
                original_asset_id=meta["original_asset_id"],
                original_sha256=meta["original_sha256"],
                file_name=meta["file_name"],
                file_size_bytes=meta["file_size_bytes"],
                page_count=0,
                is_encrypted=True,
                locked=True,
                analysis_status="locked",
                warnings=["Document requires a password before analysis."],
            )
            store.save_ir_version(meta["id"], 1, DocumentIR(document=locked_meta, pages=[]))
            return {
                "id": meta["id"],
                "file_name": locked_meta.file_name,
                "file_size_bytes": locked_meta.file_size_bytes,
                "page_count": 0,
                "current_version": 1,
                "locked": True,
                "analysis_status": "locked",
                "warnings": locked_meta.warnings,
            }
        store.delete_document(meta["id"])
        raise
    except Exception as exc:  # noqa: BLE001
        store.delete_document(meta["id"])
        raise PdfxError("PDF_PARSE_FAILED", f"Could not analyze uploaded PDF: {exc}", status_code=400) from exc


@app.post("/api/v1/documents/{document_id}/unlock")
def unlock_document(document_id: str, req: UnlockRequest) -> Dict[str, Any]:
    store = get_store()
    meta = store.get_meta(document_id)
    orig_path = store.original_pdf_path(document_id)
    doc_ir = parser.extract_document_ir(
        orig_path,
        doc_id=document_id,
        original_asset_id=meta["original_asset_id"],
        sha256=meta["original_sha256"],
        password=req.password,
    )
    doc_ir.document.file_name = meta["file_name"]
    meta["password"] = req.password
    store.update_meta(document_id, meta)
    store.save_ir_version(document_id, int(meta["current_version"]), doc_ir)
    return {"status": "unlocked", "page_count": doc_ir.document.page_count}


@app.get("/api/v1/documents", response_model=List[DocumentListItem])
def list_documents(ids: Optional[str] = Query(default=None)) -> List[DocumentListItem]:
    store = get_store()
    allowed_ids = {x.strip() for x in ids.split(",") if x.strip()} if ids is not None else None
    items = []
    for m in store.list_documents():
        if allowed_ids is not None and m["id"] not in allowed_ids:
            continue
        exports = m.get("exports", [])
        is_locked = False
        try:
            ir = store.load_ir_version(m["id"], int(m["current_version"]))
            is_locked = ir.document.locked
        except Exception:  # noqa: BLE001
            pass
        items.append(
            DocumentListItem(
                id=m["id"],
                file_name=m["file_name"],
                file_size_bytes=m["file_size_bytes"],
                page_count=m.get("page_count", 0),
                current_version=m["current_version"],
                analysis_status=m.get("analysis_status", "pending"),
                locked=is_locked,
                created_at=m["created_at"],
                warnings=m.get("warnings", []),
                can_undo=len(m.get("undo_stack", [])) > 1,
                can_redo=len(m.get("redo_stack", [])) > 0,
                operations_count=len(m.get("operations", [])),
                last_export=exports[-1] if exports else None,
            )
        )
    return items


@app.get("/api/v1/documents/{document_id}")
def get_document(document_id: str) -> Dict[str, Any]:
    store = get_store()
    meta = store.get_meta(document_id)
    ir = store.load_current_ir(document_id)
    return {
        "id": document_id,
        "file_name": meta.get("file_name") or ir.document.file_name,
        "file_size_bytes": ir.document.file_size_bytes,
        "original_sha256": ir.document.original_sha256,
        "page_count": ir.document.page_count,
        "pdf_version": ir.document.pdf_version,
        "is_encrypted": ir.document.is_encrypted,
        "locked": ir.document.locked,
        "has_digital_signatures": ir.document.has_digital_signatures,
        "has_acroform": ir.document.has_acroform,
        "page_number_pattern": ir.document.page_number_pattern,
        "current_version": meta["current_version"],
        "analysis_status": ir.document.analysis_status,
        "warnings": ir.document.warnings,
        "can_undo": len(meta.get("undo_stack", [])) > 1,
        "can_redo": len(meta.get("redo_stack", [])) > 0,
        "operations": meta.get("operations", []),
        "exports": meta.get("exports", []),
    }


@app.get("/api/v1/documents/{document_id}/original")
def stream_original_pdf(document_id: str) -> FileResponse:
    store = get_store()
    meta = store.get_meta(document_id)
    orig_path = store.original_pdf_path(document_id)
    if not orig_path.exists():
        raise HTTPException(status_code=404, detail="Original file missing")
    return FileResponse(orig_path, media_type="application/pdf", filename=meta.get("file_name", "original.pdf"))


_PREVIEW_LOCKS_GUARD = threading.Lock()
_PREVIEW_LOCKS: Dict[str, threading.Lock] = {}


def _get_preview_lock(key: str) -> threading.Lock:
    with _PREVIEW_LOCKS_GUARD:
        lock = _PREVIEW_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PREVIEW_LOCKS[key] = lock
        return lock


def _ensure_working_pdf(store: LocalDocumentStore, document_id: str) -> Path:
    meta = store.get_meta(document_id)
    curr_v = int(meta["current_version"])
    orig_path = store.original_pdf_path(document_id)
    if curr_v == 1:
        return orig_path
    preview_path = store.working_pdf_path(document_id, curr_v)
    if preview_path.exists():
        return preview_path
    lock = _get_preview_lock(f"{document_id}:{curr_v}")
    with lock:
        if not preview_path.exists():
            orig_ir = store.load_ir_version(document_id, 1)
            work_ir = store.load_ir_version(document_id, curr_v)
            export_pdf_from_ir(orig_path, orig_ir, work_ir, preview_path, password=meta.get("password"))
    return preview_path


@app.get("/api/v1/documents/{document_id}/working-pdf")
def stream_working_pdf(document_id: str) -> FileResponse:
    store = get_store()
    pdf_path = _ensure_working_pdf(store, document_id)
    return FileResponse(pdf_path, media_type="application/pdf", filename="working.pdf")


@app.get("/api/v1/documents/{document_id}/thumbnail")
def get_thumbnail(document_id: str, page: int = Query(default=0, ge=0)) -> Response:
    store = get_store()
    meta = store.get_meta(document_id)
    curr_v = int(meta["current_version"])
    pdf_path = _ensure_working_pdf(store, document_id)
    thumb_path = store.thumbnail_path(document_id, page, version=curr_v)
    if not thumb_path.exists():
        try:
            png_bytes = renderer.render_page_png(pdf_path, page_index=page, scale=0.35)
        except IndexError as exc:
            raise PdfxError("ELEMENT_NOT_FOUND", str(exc), status_code=404) from exc
        thumb_path.write_bytes(png_bytes)
    return Response(content=thumb_path.read_bytes(), media_type="image/png")


@app.delete("/api/v1/documents/{document_id}")
def delete_document(document_id: str) -> Dict[str, str]:
    store = get_store()
    store.delete_document(document_id)
    return {"status": "deleted", "id": document_id}


@app.post("/api/v1/documents/{document_id}/analysis")
def run_analysis(document_id: str) -> Dict[str, Any]:
    store = get_store()
    meta = store.get_meta(document_id)
    orig_path = store.original_pdf_path(document_id)
    doc_ir = parser.extract_document_ir(
        orig_path,
        doc_id=document_id,
        original_asset_id=meta["original_asset_id"],
        sha256=meta["original_sha256"],
        password=meta.get("password"),
    )
    doc_ir.document.document_version = int(meta["current_version"])
    store.save_ir_version(document_id, int(meta["current_version"]), doc_ir)
    return {"status": "completed", "document_version": meta["current_version"], "page_count": len(doc_ir.pages)}


@app.get("/api/v1/documents/{document_id}/analysis")
def get_analysis(document_id: str) -> Dict[str, Any]:
    store = get_store()
    ir = store.load_current_ir(document_id)
    return {
        "schema_version": ir.schema_version,
        "document": ir.document.model_dump(),
        "pages": [
            {
                "id": p.id,
                "index": p.index,
                "page_class": p.page_class,
                "ocr_completed": p.ocr_completed,
                "is_generated": p.is_generated,
                "is_intentional_blank": p.is_intentional_blank,
                "geometry": p.geometry.model_dump(),
                "text_block_count": len(p.text_blocks),
                "table_count": len(p.tables),
                "image_count": len(p.images),
                "link_count": len(p.links),
                "warnings": p.warnings,
            }
            for p in ir.pages
        ],
    }


@app.get("/api/v1/documents/{document_id}/pages/{page_index}")
def get_page_ir(document_id: str, page_index: int) -> Dict[str, Any]:
    store = get_store()
    ir = store.load_current_ir(document_id)
    if ir.document.locked:
        raise PdfxError("PDF_PASSWORD_REQUIRED", "Document is locked.", status_code=423)
    if page_index < 0 or page_index >= len(ir.pages):
        raise PdfxError("ELEMENT_NOT_FOUND", f"Page {page_index} out of range.", status_code=404)
    return {
        "document_version": ir.document.document_version,
        "page": ir.pages[page_index].model_dump(),
    }


@app.post("/api/v1/documents/{document_id}/ocr")
def run_ocr(document_id: str, req: OcrRequest) -> Dict[str, Any]:
    store = get_store()
    meta = store.get_meta(document_id)
    curr_v = int(meta["current_version"])
    curr_ir = store.load_ir_version(document_id, curr_v)
    next_ir = curr_ir.model_copy(deep=True)
    orig_path = store.original_pdf_path(document_id)

    target_indices = (
        [req.page_index]
        if req.page_index is not None
        else [p.index for p in next_ir.pages if p.page_class in ("scanned_image", "mixed")]
    )
    if not target_indices and next_ir.pages:
        target_indices = [0]

    recognized_blocks = 0
    for idx in target_indices:
        if idx < 0 or idx >= len(next_ir.pages):
            raise PdfxError("ELEMENT_NOT_FOUND", f"Page {idx} out of range.", status_code=404)
        run_ocr_on_page(orig_path, next_ir.pages[idx], dpi=req.dpi, languages=req.languages)
        recognized_blocks += len([b for b in next_ir.pages[idx].text_blocks if b.source_type == "ocr"])

    new_v = max(int(meta.get("max_version", 1)), curr_v) + 1
    next_ir.document.document_version = new_v
    store.working_pdf_path(document_id, new_v).unlink(missing_ok=True)
    store.save_ir_version(document_id, new_v, next_ir)
    meta["current_version"] = new_v
    meta["max_version"] = new_v
    meta.setdefault("undo_stack", [1]).append(new_v)
    meta["redo_stack"] = []
    meta.setdefault("operations", []).append(
        {
            "operation_id": f"ocr-{uuid.uuid4().hex[:8]}",
            "version": new_v,
            "page_index": target_indices[0] if target_indices else 0,
            "operation_type": "run_ocr",
            "layout_strategy": "ocr",
            "warnings": [],
        }
    )
    store.update_meta(document_id, meta)
    return {
        "document_version": new_v,
        "pages_processed": target_indices,
        "recognized_blocks": recognized_blocks,
    }


@app.post("/api/v1/documents/{document_id}/images")
async def upload_image_asset(document_id: str, file: UploadFile = File(...)) -> Dict[str, Any]:
    store = get_store()
    store.get_meta(document_id)
    raw = await file.read()
    if not raw:
        raise PdfxError("INVALID_FILE", "Empty image upload.", status_code=400)
    ext = Path(file.filename or "img.png").suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg"):
        raise PdfxError("INVALID_FILE", "Only PNG and JPEG images are supported.", status_code=400)
    asset_name = f"{uuid.uuid4().hex[:10]}{ext}"
    asset_path = store.asset_dir(document_id) / asset_name
    asset_path.write_bytes(raw)
    return {"asset_name": asset_name}


@app.post("/api/v1/documents/{document_id}/edits", response_model=EditOperationResponse)
def apply_edit(document_id: str, req: EditOperationRequest) -> EditOperationResponse:
    store = get_store()
    meta = store.get_meta(document_id)
    curr_v = int(meta["current_version"])

    for op in meta.get("operations", []):
        if op["operation_id"] == req.operation_id:
            return EditOperationResponse(
                operation_id=req.operation_id,
                document_version=curr_v,
                element_id=op.get("element_id"),
                layout_strategy=op.get("layout_strategy", "cached"),
                affected_pages=op.get("affected_pages", [req.page_index]),
                warnings=op.get("warnings", []),
                can_undo=len(meta.get("undo_stack", [])) > 1,
                can_redo=len(meta.get("redo_stack", [])) > 0,
            )

    if req.base_document_version != curr_v:
        raise PdfxError(
            "DOCUMENT_VERSION_CONFLICT",
            f"Expected version {curr_v}, received {req.base_document_version}.",
            status_code=409,
            details={"current_version": curr_v},
        )

    asset_path: Optional[Path] = None
    if req.payload.asset_name:
        safe_name = Path(req.payload.asset_name).name
        asset_path = store.asset_dir(document_id) / safe_name

    curr_ir = store.load_ir_version(document_id, curr_v)
    next_ir, info = apply_edit_to_ir(
        curr_ir,
        page_index=req.page_index,
        element_id=req.target_element_id,
        operation_type=req.operation_type,
        new_text=req.payload.text,
        font_size=req.payload.font_size,
        fill_color=req.payload.fill_color,
        font_weight=req.payload.font_weight,
        italic=req.payload.italic,
        alignment=req.payload.alignment,
        line_height=req.payload.line_height,
        bbox=req.payload.bbox,
        allow_local_reflow=req.options.allow_local_reflow,
        allow_page_reconstruction=req.options.allow_page_reconstruction,
        row_index=req.payload.row_index,
        col_index=req.payload.col_index,
        has_header_row=req.payload.has_header_row,
        asset_path=asset_path,
        preserve_aspect_ratio=req.payload.preserve_aspect_ratio,
        crop_norm=req.payload.crop_norm,
        force=req.options.force,
        scope=req.payload.scope,
    )

    new_v = max(int(meta.get("max_version", 1)), curr_v) + 1
    next_ir.document.document_version = new_v
    store.working_pdf_path(document_id, new_v).unlink(missing_ok=True)
    store.save_ir_version(document_id, new_v, next_ir)

    meta["current_version"] = new_v
    meta["max_version"] = new_v
    meta.setdefault("undo_stack", [1]).append(new_v)
    meta["redo_stack"] = []
    meta.setdefault("operations", []).append(
        {
            "operation_id": req.operation_id,
            "version": new_v,
            "page_index": req.page_index,
            "operation_type": req.operation_type,
            "element_id": info.get("element_id"),
            "layout_strategy": info.get("layout_strategy"),
            "affected_pages": info.get("affected_pages", [req.page_index]),
            "warnings": info.get("warnings", []),
        }
    )
    store.update_meta(document_id, meta)

    return EditOperationResponse(
        operation_id=req.operation_id,
        document_version=new_v,
        element_id=str(info["element_id"]) if info.get("element_id") else None,
        layout_strategy=str(info["layout_strategy"]),
        affected_pages=list(info.get("affected_pages", [req.page_index])),  # type: ignore[arg-type]
        warnings=list(info.get("warnings", [])),  # type: ignore[arg-type]
        can_undo=len(meta["undo_stack"]) > 1,
        can_redo=False,
    )


def _clipboard_summary(clip: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not clip:
        return {"has_item": False, "item": None}
    el = clip["element"]
    container = el.get("container") if clip["element_type"] == "text_block" else None
    bbox = (container or el).get("bbox", [0, 0, 100, 24])
    return {
        "has_item": True,
        "item": {
            "element_type": clip["element_type"],
            "copy_scope": clip.get("copy_scope", "box"),
            "label": clip["label"],
            "source_document_id": clip["source_document_id"],
            "source_page_index": clip["source_page_index"],
            "width": round(float(bbox[2]) - float(bbox[0]), 2),
            "height": round(float(bbox[3]) - float(bbox[1]), 2),
            "fill_color": container.get("fill_color") if container else None,
            "stroke_color": container.get("stroke_color") if container else None,
        },
    }


@app.get("/api/v1/clipboard")
def get_clipboard() -> Dict[str, Any]:
    store = get_store()
    return _clipboard_summary(store.load_clipboard())


@app.post("/api/v1/clipboard/copy")
def copy_element_to_clipboard(req: CopyElementRequest) -> Dict[str, Any]:
    store = get_store()
    meta = store.get_meta(req.document_id)
    curr_ir = store.load_current_ir(req.document_id)
    if curr_ir.document.locked:
        raise PdfxError("PDF_PASSWORD_REQUIRED", "Document is locked.", status_code=423)
    if req.page_index < 0 or req.page_index >= len(curr_ir.pages):
        raise PdfxError("ELEMENT_NOT_FOUND", f"Page {req.page_index} out of range.", status_code=404)

    page = curr_ir.pages[req.page_index]
    element_type: Optional[str] = None
    element_dump: Optional[Dict[str, Any]] = None
    label = ""
    clipboard_asset: Optional[str] = None

    tb = next((b for b in page.text_blocks if b.id == req.element_id), None)
    if tb is not None:
        element_type = "text_block"
        element_dump = tb.model_dump()
        snippet = " ".join(tb.content.split())[:36]
        if req.copy_scope == "content" or tb.container is None:
            element_dump["container"] = None
            label = f"Text: {snippet}" if snippet else "Text block"
        else:
            label = f"Box: {snippet}" if snippet else "Shaded Box"

    if element_dump is None:
        tbl = next((t for t in page.tables if t.id == req.element_id), None)
        if tbl is not None:
            element_type = "table"
            element_dump = tbl.model_dump()
            label = f"Table ({tbl.row_count}×{tbl.col_count})"

    if element_dump is None:
        im = next((i for i in page.images if i.id == req.element_id), None)
        if im is not None:
            element_type = "image"
            element_dump = im.model_dump()
            clip_png = store.clipboard_dir() / f"clip_{uuid.uuid4().hex[:8]}.png"
            # Remove stale clipboard PNGs before saving the new one
            for old_png in store.clipboard_dir().glob("clip_*.png"):
                old_png.unlink(missing_ok=True)
            src_pdf_path = _ensure_working_pdf(store, req.document_id)
            extract_element_image_png(
                src_pdf_path=src_pdf_path,
                page_index=req.page_index,
                img_el=im,
                dest_path=clip_png,
                page_geometry=page.geometry,
                password=meta.get("password"),
                render_fallback_fn=renderer.render_page_png,
            )
            clipboard_asset = clip_png.name
            label = f"Image ({im.width_px or '?'}×{im.height_px or '?'} px)"

    if element_type is None or element_dump is None:
        raise PdfxError("ELEMENT_NOT_EDITABLE", "Selected element type cannot be copied.", status_code=400)

    clip_payload = {
        "element_type": element_type,
        "copy_scope": req.copy_scope,
        "label": label,
        "source_document_id": req.document_id,
        "source_page_index": req.page_index,
        "element": element_dump,
        "clipboard_asset": clipboard_asset,
    }
    store.save_clipboard(clip_payload)
    return _clipboard_summary(clip_payload)


@app.post("/api/v1/documents/{document_id}/paste", response_model=EditOperationResponse)
def paste_element_from_clipboard(document_id: str, req: PasteElementRequest) -> EditOperationResponse:
    store = get_store()
    meta = store.get_meta(document_id)
    curr_v = int(meta["current_version"])

    for op in meta.get("operations", []):
        if op["operation_id"] == req.operation_id:
            return EditOperationResponse(
                operation_id=req.operation_id,
                document_version=curr_v,
                element_id=op.get("element_id"),
                layout_strategy=op.get("layout_strategy", "cached"),
                affected_pages=op.get("affected_pages", [req.page_index]),
                warnings=op.get("warnings", []),
                can_undo=len(meta.get("undo_stack", [])) > 1,
                can_redo=len(meta.get("redo_stack", [])) > 0,
            )

    if req.base_document_version != curr_v:
        raise PdfxError(
            "DOCUMENT_VERSION_CONFLICT",
            f"Expected version {curr_v}, received {req.base_document_version}.",
            status_code=409,
            details={"current_version": curr_v},
        )

    clip = store.load_clipboard()
    if not clip:
        raise PdfxError("ELEMENT_NOT_FOUND", "Clipboard is empty. Copy an item first.", status_code=400)

    pasted_asset_path: Optional[Path] = None
    if clip["element_type"] == "image":
        clip_asset_name = clip.get("clipboard_asset")
        if clip_asset_name:
            src_clip_file = store.clipboard_dir() / Path(clip_asset_name).name
            if src_clip_file.exists():
                dest_name = f"pasted_{uuid.uuid4().hex[:10]}.png"
                pasted_asset_path = store.asset_dir(document_id) / dest_name
                shutil.copy2(src_clip_file, pasted_asset_path)

    same_page = (
        clip.get("source_document_id") == document_id
        and int(clip.get("source_page_index", -1)) == req.page_index
    )
    default_offset = (18.0, 18.0) if same_page else (0.0, 0.0)

    curr_ir = store.load_ir_version(document_id, curr_v)
    next_ir, info = paste_element_to_ir(
        target_ir=curr_ir,
        target_page_index=req.page_index,
        element_type=clip["element_type"],
        element_data=clip["element"],
        x=req.x,
        y=req.y,
        pasted_asset_path=pasted_asset_path,
        default_offset=default_offset,
    )

    new_v = max(int(meta.get("max_version", 1)), curr_v) + 1
    next_ir.document.document_version = new_v
    store.working_pdf_path(document_id, new_v).unlink(missing_ok=True)
    store.save_ir_version(document_id, new_v, next_ir)

    meta["current_version"] = new_v
    meta["max_version"] = new_v
    meta.setdefault("undo_stack", [1]).append(new_v)
    meta["redo_stack"] = []
    meta.setdefault("operations", []).append(
        {
            "operation_id": req.operation_id,
            "version": new_v,
            "page_index": req.page_index,
            "operation_type": "paste_element",
            "element_id": info.get("element_id"),
            "layout_strategy": info.get("layout_strategy"),
            "affected_pages": info.get("affected_pages", [req.page_index]),
            "warnings": info.get("warnings", []),
        }
    )
    store.update_meta(document_id, meta)

    return EditOperationResponse(
        operation_id=req.operation_id,
        document_version=new_v,
        element_id=str(info["element_id"]) if info.get("element_id") else None,
        layout_strategy=str(info["layout_strategy"]),
        affected_pages=list(info.get("affected_pages", [req.page_index])),  # type: ignore[arg-type]
        warnings=list(info.get("warnings", [])),  # type: ignore[arg-type]
        can_undo=len(meta["undo_stack"]) > 1,
        can_redo=False,
    )


@app.get("/api/v1/documents/{document_id}/edits")
def get_edit_history(document_id: str) -> Dict[str, Any]:
    store = get_store()
    meta = store.get_meta(document_id)
    return {
        "current_version": meta["current_version"],
        "undo_stack": meta.get("undo_stack", [1]),
        "redo_stack": meta.get("redo_stack", []),
        "operations": meta.get("operations", []),
    }


@app.post("/api/v1/documents/{document_id}/rollback")
def rollback_to_version(document_id: str, req: RollbackRequest) -> Dict[str, Any]:
    store = get_store()
    meta = store.get_meta(document_id)
    target_ir = store.load_ir_version(document_id, req.target_version)
    curr_v = int(meta["current_version"])
    new_v = max(int(meta.get("max_version", 1)), curr_v, max(meta.get("undo_stack", [1]))) + 1
    restored = target_ir.model_copy(deep=True)
    restored.document.document_version = new_v
    store.working_pdf_path(document_id, new_v).unlink(missing_ok=True)
    store.save_ir_version(document_id, new_v, restored)

    meta["current_version"] = new_v
    meta["max_version"] = new_v
    meta.setdefault("undo_stack", [1]).append(new_v)
    meta["redo_stack"] = []
    meta.setdefault("operations", []).append(
        {
            "operation_id": f"rollback-{uuid.uuid4().hex[:8]}",
            "version": new_v,
            "page_index": 0,
            "operation_type": f"rollback_to_v{req.target_version}",
            "layout_strategy": "rollback",
            "warnings": [],
        }
    )
    store.update_meta(document_id, meta)
    return {"document_version": new_v, "can_undo": True, "can_redo": False}


@app.post("/api/v1/documents/{document_id}/undo")
def undo_edit(document_id: str) -> Dict[str, Any]:
    store = get_store()
    meta = store.get_meta(document_id)
    undo_stack: List[int] = meta.get("undo_stack", [1])
    if len(undo_stack) <= 1:
        raise PdfxError("ELEMENT_NOT_EDITABLE", "Nothing left to undo.", status_code=400)
    undone_v = undo_stack.pop()
    meta.setdefault("redo_stack", []).append(undone_v)
    meta["current_version"] = undo_stack[-1]
    store.update_meta(document_id, meta)
    return {
        "document_version": meta["current_version"],
        "can_undo": len(undo_stack) > 1,
        "can_redo": len(meta["redo_stack"]) > 0,
    }


@app.post("/api/v1/documents/{document_id}/redo")
def redo_edit(document_id: str) -> Dict[str, Any]:
    store = get_store()
    meta = store.get_meta(document_id)
    redo_stack: List[int] = meta.get("redo_stack", [])
    if not redo_stack:
        raise PdfxError("ELEMENT_NOT_EDITABLE", "Nothing to redo.", status_code=400)
    restored_v = redo_stack.pop()
    meta.setdefault("undo_stack", [1]).append(restored_v)
    meta["current_version"] = restored_v
    store.update_meta(document_id, meta)
    return {
        "document_version": meta["current_version"],
        "can_undo": len(meta["undo_stack"]) > 1,
        "can_redo": len(redo_stack) > 0,
    }


@app.post("/api/v1/documents/{document_id}/exports", response_model=ExportResponse)
def export_document(document_id: str) -> ExportResponse:
    store = get_store()
    meta = store.get_meta(document_id)
    curr_v = int(meta["current_version"])
    orig_path = store.original_pdf_path(document_id)
    orig_ir = store.load_ir_version(document_id, 1)
    work_ir = store.load_ir_version(document_id, curr_v)

    export_id = uuid.uuid4().hex[:10]
    out_path = store.export_pdf_path(document_id, export_id)
    val_info = export_pdf_from_ir(orig_path, orig_ir, work_ir, out_path, password=meta.get("password"))
    out_sha = hashlib.sha256(out_path.read_bytes()).hexdigest()

    export_record = {
        "export_id": export_id,
        "document_version": curr_v,
        "valid": bool(val_info["valid"]),
        "page_count": int(val_info["page_count"]),  # type: ignore[arg-type]
        "sha256": out_sha,
        "download_url": f"/api/v1/documents/{document_id}/exports/{export_id}/download",
        "warnings": list(val_info.get("warnings", [])),  # type: ignore[arg-type]
    }
    meta.setdefault("exports", []).append(export_record)
    store.update_meta(document_id, meta)

    return ExportResponse(document_id=document_id, **export_record)


@app.get("/api/v1/documents/{document_id}/exports/{export_id}/download")
def download_export(document_id: str, export_id: str) -> FileResponse:
    store = get_store()
    meta = store.get_meta(document_id)
    out_path = store.export_pdf_path(document_id, export_id)
    if not out_path.exists():
        raise PdfxError("ELEMENT_NOT_FOUND", "Export artifact not found.", status_code=404)
    base_name = meta["file_name"].rsplit(".", 1)[0]
    return FileResponse(out_path, media_type="application/pdf", filename=f"{base_name}_edited.pdf")
