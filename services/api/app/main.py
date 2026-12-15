"""FastAPI application for PDFX Core local prototype."""

from __future__ import annotations

import hashlib
import os
import uuid
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from pdfx.adapters.hybrid_parser import HybridPdfParser
from pdfx.adapters.pypdfium_renderer import PyPdfiumRenderer
from pdfx.editing.text_editor import apply_text_edit_to_ir, export_pdf_from_ir
from pdfx.exceptions import PdfxError
from pdfx.ir.models import DocumentIR

from app.schemas import DocumentListItem, EditOperationRequest, EditOperationResponse, ExportResponse
from app.storage import LocalDocumentStore


MAX_UPLOAD_BYTES = int(os.environ.get("PDFX_MAX_UPLOAD_BYTES", 50 * 1024 * 1024))
MAX_PAGE_COUNT = int(os.environ.get("PDFX_MAX_PAGES", 200))

app = FastAPI(title="PDFX Core Prototype API", version="0.1.0")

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
async def upload_document(file: UploadFile = File(...)) -> Dict[str, Any]:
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
        doc_meta = parser.inspect_document(
            orig_path,
            doc_id=meta["id"],
            original_asset_id=meta["original_asset_id"],
            sha256=meta["original_sha256"],
        )
        if doc_meta.page_count > MAX_PAGE_COUNT:
            raise PdfxError(
                "PROCESSING_LIMIT_EXCEEDED",
                f"Document has {doc_meta.page_count} pages (limit {MAX_PAGE_COUNT}).",
                status_code=413,
            )
        pages = parser.extract_pages(orig_path, doc_id=meta["id"])
        doc_meta.analysis_status = "completed"
        doc_ir = DocumentIR(document=doc_meta, pages=pages)
        store.save_ir_version(meta["id"], 1, doc_ir)
    except PdfxError:
        store.delete_document(meta["id"])
        raise
    except Exception as exc:  # noqa: BLE001
        store.delete_document(meta["id"])
        raise PdfxError("PDF_PARSE_FAILED", f"Could not analyze uploaded PDF: {exc}", status_code=400) from exc

    return {
        "id": meta["id"],
        "file_name": doc_meta.file_name,
        "file_size_bytes": doc_meta.file_size_bytes,
        "page_count": doc_meta.page_count,
        "current_version": 1,
        "analysis_status": doc_meta.analysis_status,
        "warnings": doc_meta.warnings,
    }


@app.get("/api/v1/documents", response_model=List[DocumentListItem])
def list_documents() -> List[DocumentListItem]:
    store = get_store()
    items = []
    for m in store.list_documents():
        exports = m.get("exports", [])
        items.append(
            DocumentListItem(
                id=m["id"],
                file_name=m["file_name"],
                file_size_bytes=m["file_size_bytes"],
                page_count=m.get("page_count", 0),
                current_version=m["current_version"],
                analysis_status=m.get("analysis_status", "pending"),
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
        "file_name": ir.document.file_name,
        "file_size_bytes": ir.document.file_size_bytes,
        "original_sha256": ir.document.original_sha256,
        "page_count": ir.document.page_count,
        "pdf_version": ir.document.pdf_version,
        "is_encrypted": ir.document.is_encrypted,
        "has_digital_signatures": ir.document.has_digital_signatures,
        "has_acroform": ir.document.has_acroform,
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
    store.get_meta(document_id)
    orig_path = store.original_pdf_path(document_id)
    if not orig_path.exists():
        raise HTTPException(status_code=404, detail="Original file missing")
    return FileResponse(orig_path, media_type="application/pdf", filename="original.pdf")


@app.get("/api/v1/documents/{document_id}/working-pdf")
def stream_working_pdf(document_id: str) -> FileResponse:
    """Stream a validated PDF reflecting committed edits (or original.pdf if version == 1)."""
    store = get_store()
    meta = store.get_meta(document_id)
    curr_v = int(meta["current_version"])
    orig_path = store.original_pdf_path(document_id)
    if curr_v == 1:
        return FileResponse(orig_path, media_type="application/pdf", filename="working.pdf")

    preview_path = store.working_pdf_path(document_id, curr_v)
    if not preview_path.exists():
        orig_ir = store.load_ir_version(document_id, 1)
        work_ir = store.load_ir_version(document_id, curr_v)
        export_pdf_from_ir(orig_path, orig_ir, work_ir, preview_path)
    return FileResponse(preview_path, media_type="application/pdf", filename=f"working_v{curr_v}.pdf")


@app.get("/api/v1/documents/{document_id}/thumbnail")
def get_thumbnail(document_id: str, page: int = Query(default=0, ge=0)) -> Response:
    store = get_store()
    store.get_meta(document_id)
    orig_path = store.original_pdf_path(document_id)
    thumb_path = store.thumbnail_path(document_id, page)
    if not thumb_path.exists():
        try:
            png_bytes = renderer.render_page_png(orig_path, page_index=page, scale=0.35)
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
    doc_meta = parser.inspect_document(
        orig_path,
        doc_id=document_id,
        original_asset_id=meta["original_asset_id"],
        sha256=meta["original_sha256"],
    )
    pages = parser.extract_pages(orig_path, doc_id=document_id)
    doc_meta.analysis_status = "completed"
    doc_meta.document_version = int(meta["current_version"])
    ir = DocumentIR(document=doc_meta, pages=pages)
    store.save_ir_version(document_id, int(meta["current_version"]), ir)
    return {"status": "completed", "document_version": meta["current_version"], "page_count": len(pages)}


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
                "geometry": p.geometry.model_dump(),
                "text_block_count": len(p.text_blocks),
                "image_count": len(p.images),
                "warnings": p.warnings,
            }
            for p in ir.pages
        ],
    }


@app.get("/api/v1/documents/{document_id}/pages/{page_index}")
def get_page_ir(document_id: str, page_index: int) -> Dict[str, Any]:
    store = get_store()
    ir = store.load_current_ir(document_id)
    if page_index < 0 or page_index >= len(ir.pages):
        raise PdfxError("ELEMENT_NOT_FOUND", f"Page {page_index} out of range.", status_code=404)
    return {
        "document_version": ir.document.document_version,
        "page": ir.pages[page_index].model_dump(),
    }


@app.post("/api/v1/documents/{document_id}/edits", response_model=EditOperationResponse)
def apply_edit(document_id: str, req: EditOperationRequest) -> EditOperationResponse:
    store = get_store()
    meta = store.get_meta(document_id)
    curr_v = int(meta["current_version"])

    # Idempotency check for duplicate operation_id
    for op in meta.get("operations", []):
        if op["operation_id"] == req.operation_id:
            return EditOperationResponse(
                operation_id=req.operation_id,
                document_version=curr_v,
                element_id=op.get("element_id"),
                layout_strategy=op.get("layout_strategy", "cached"),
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

    curr_ir = store.load_ir_version(document_id, curr_v)
    next_ir, info = apply_text_edit_to_ir(
        curr_ir,
        page_index=req.page_index,
        element_id=req.target_element_id,
        operation_type=req.operation_type,
        new_text=req.payload.text,
        font_size=req.payload.font_size,
        fill_color=req.payload.fill_color,
        font_weight=req.payload.font_weight,
        italic=req.payload.italic,
        bbox=req.payload.bbox,
        allow_local_reflow=req.options.allow_local_reflow,
    )

    new_v = next_ir.document.document_version
    store.save_ir_version(document_id, new_v, next_ir)

    meta["current_version"] = new_v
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
            "warnings": info.get("warnings", []),
        }
    )
    store.update_meta(document_id, meta)

    return EditOperationResponse(
        operation_id=req.operation_id,
        document_version=new_v,
        element_id=str(info["element_id"]) if info.get("element_id") else None,
        layout_strategy=str(info["layout_strategy"]),
        warnings=list(info.get("warnings", [])),  # type: ignore[arg-type]
        can_undo=len(meta["undo_stack"]) > 1,
        can_redo=False,
    )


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
    val_info = export_pdf_from_ir(orig_path, orig_ir, work_ir, out_path)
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
