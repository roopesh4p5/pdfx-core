"""Local filesystem storage for immutable originals, versioned IRs, thumbnails, and exports."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from pdfx.exceptions import PdfxError
from pdfx.ir.models import DocumentIR


DEFAULT_DATA_DIR = Path(__file__).resolve().parents[3] / "data"


def get_data_dir() -> Path:
    env_dir = os.environ.get("PDFX_DATA_DIR")
    if env_dir:
        base = Path(env_dir)
    elif os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV"):
        base = Path("/tmp/pdfx_data")
    else:
        base = DEFAULT_DATA_DIR
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        base = Path("/tmp/pdfx_data")
        base.mkdir(parents=True, exist_ok=True)
    return base


class LocalDocumentStore:
    def __init__(self, base_dir: Optional[Path] = None) -> None:
        self.base_dir = base_dir or get_data_dir()
        self.docs_dir = self.base_dir / "documents"
        self.docs_dir.mkdir(parents=True, exist_ok=True)

    def _doc_dir(self, doc_id: str) -> Path:
        # Prevent path traversal
        safe_id = Path(doc_id).name
        if safe_id != doc_id or not safe_id:
            raise PdfxError("INVALID_FILE", "Invalid document ID.", status_code=400)
        return self.docs_dir / safe_id

    def original_pdf_path(self, doc_id: str) -> Path:
        return self._doc_dir(doc_id) / "original.pdf"

    def working_pdf_path(self, doc_id: str, version: int) -> Path:
        return self._doc_dir(doc_id) / "previews" / f"v{version}.pdf"

    def asset_dir(self, doc_id: str) -> Path:
        p = self._doc_dir(doc_id) / "assets"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def thumbnail_path(self, doc_id: str, page_index: int, version: int = 1) -> Path:
        return self._doc_dir(doc_id) / "thumbnails" / f"v{version}_p{page_index}.png"

    def export_pdf_path(self, doc_id: str, export_id: str) -> Path:
        safe_exp = Path(export_id).name
        return self._doc_dir(doc_id) / "exports" / f"{safe_exp}.pdf"

    def _meta_path(self, doc_id: str) -> Path:
        return self._doc_dir(doc_id) / "meta.json"

    def _version_ir_path(self, doc_id: str, version: int) -> Path:
        return self._doc_dir(doc_id) / "versions" / f"v{version}.json"

    def create_document_workspace(self, file_name: str, raw_bytes: bytes) -> Dict[str, Any]:
        doc_id = uuid.uuid4().hex[:12]
        asset_id = uuid.uuid4().hex[:12]
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        doc_dir = self._doc_dir(doc_id)
        (doc_dir / "versions").mkdir(parents=True, exist_ok=True)
        (doc_dir / "thumbnails").mkdir(parents=True, exist_ok=True)
        (doc_dir / "exports").mkdir(parents=True, exist_ok=True)
        (doc_dir / "previews").mkdir(parents=True, exist_ok=True)

        orig_path = self.original_pdf_path(doc_id)
        orig_path.write_bytes(raw_bytes)

        record = {
            "id": doc_id,
            "original_asset_id": asset_id,
            "original_sha256": sha256,
            "file_name": Path(file_name).name or "document.pdf",
            "file_size_bytes": len(raw_bytes),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "current_version": 1,
            "undo_stack": [1],
            "redo_stack": [],
            "operations": [],
            "exports": [],
        }
        self._save_meta(doc_id, record)
        return record

    def _save_meta(self, doc_id: str, meta: Dict[str, Any]) -> None:
        self._meta_path(doc_id).write_text(json.dumps(meta, indent=2), encoding="utf-8")

    def get_meta(self, doc_id: str) -> Dict[str, Any]:
        path = self._meta_path(doc_id)
        if not path.exists():
            raise PdfxError("ELEMENT_NOT_FOUND", f"Document '{doc_id}' not found.", status_code=404)
        return json.loads(path.read_text(encoding="utf-8"))

    def update_meta(self, doc_id: str, meta: Dict[str, Any]) -> None:
        self._save_meta(doc_id, meta)

    def save_ir_version(self, doc_id: str, version: int, doc_ir: DocumentIR) -> None:
        path = self._version_ir_path(doc_id, version)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(doc_ir.model_dump_json(indent=2), encoding="utf-8")

    def load_ir_version(self, doc_id: str, version: int) -> DocumentIR:
        path = self._version_ir_path(doc_id, version)
        if not path.exists():
            raise PdfxError("DOCUMENT_NOT_ANALYSED", f"IR version {version} not found for '{doc_id}'.", status_code=404)
        return DocumentIR.model_validate_json(path.read_text(encoding="utf-8"))

    def load_current_ir(self, doc_id: str) -> DocumentIR:
        meta = self.get_meta(doc_id)
        return self.load_ir_version(doc_id, int(meta["current_version"]))

    def list_documents(self) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        for entry in sorted(self.docs_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            meta_file = entry / "meta.json"
            if meta_file.exists():
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
                try:
                    ir = self.load_ir_version(meta["id"], int(meta["current_version"]))
                    meta["page_count"] = ir.document.page_count
                    meta["analysis_status"] = ir.document.analysis_status
                    meta["warnings"] = ir.document.warnings
                except Exception:  # noqa: BLE001
                    meta["page_count"] = 0
                    meta["analysis_status"] = "pending"
                    meta["warnings"] = []
                results.append(meta)
        return results

    def delete_document(self, doc_id: str) -> None:
        doc_dir = self._doc_dir(doc_id)
        if not doc_dir.exists():
            raise PdfxError("ELEMENT_NOT_FOUND", f"Document '{doc_id}' not found.", status_code=404)
        shutil.rmtree(doc_dir)

    def clipboard_dir(self) -> Path:
        p = self.base_dir / "clipboard"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def clipboard_item_path(self) -> Path:
        return self.clipboard_dir() / "item.json"

    def save_clipboard(self, payload: Dict[str, Any]) -> None:
        self.clipboard_item_path().write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def load_clipboard(self) -> Optional[Dict[str, Any]]:
        path = self.clipboard_item_path()
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
