"""FastAPI integration tests covering upload, analysis, edit, undo/redo, conflict, and validated export."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pikepdf
import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient

from app.main import app


def _make_pdf_bytes() -> bytes:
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
        b"BT /F2 18 Tf 72 720 Td (Prototype Design Spec) Tj ET\n"
        b"BT /F1 12 Tf 72 690 Td (Status: Initial Draft) Tj ET\n"
    )
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("PDFX_DATA_DIR", str(tmp_path / "data"))
    return TestClient(app)


def test_reject_non_pdf(client: TestClient) -> None:
    res = client.post(
        "/api/v1/documents",
        files={"file": ("bad.pdf", b"not a pdf file", "application/pdf")},
    )
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "INVALID_FILE"


def test_full_edit_undo_redo_export_flow(client: TestClient) -> None:
    pdf_bytes = _make_pdf_bytes()
    orig_sha = hashlib.sha256(pdf_bytes).hexdigest()

    # 1. Upload
    up = client.post(
        "/api/v1/documents",
        files={"file": ("spec.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == 200
    doc_id = up.json()["id"]
    assert up.json()["page_count"] == 1

    # 2. Thumbnail & Original stream
    thumb = client.get(f"/api/v1/documents/{doc_id}/thumbnail?page=0")
    assert thumb.status_code == 200
    assert thumb.headers["content-type"] == "image/png"
    assert thumb.content.startswith(b"\x89PNG")

    # 3. Get Page IR
    page_res = client.get(f"/api/v1/documents/{doc_id}/pages/0")
    assert page_res.status_code == 200
    blocks = page_res.json()["page"]["text_blocks"]
    target = next(b for b in blocks if "Initial Draft" in b["content"])

    # 4. Edit text
    edit_res = client.post(
        f"/api/v1/documents/{doc_id}/edits",
        json={
            "operation_id": "op-1",
            "base_document_version": 1,
            "page_index": 0,
            "target_element_id": target["id"],
            "operation_type": "replace_text",
            "payload": {"text": "Status: Ready Review"},
        },
    )
    assert edit_res.status_code == 200
    assert edit_res.json()["document_version"] == 2
    assert edit_res.json()["can_undo"] is True

    # 5. Version conflict check
    conflict = client.post(
        f"/api/v1/documents/{doc_id}/edits",
        json={
            "operation_id": "op-stale",
            "base_document_version": 1,
            "page_index": 0,
            "target_element_id": target["id"],
            "operation_type": "replace_text",
            "payload": {"text": "Stale"},
        },
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "DOCUMENT_VERSION_CONFLICT"

    # 6. Undo & Redo
    u = client.post(f"/api/v1/documents/{doc_id}/undo")
    assert u.status_code == 200
    assert u.json()["document_version"] == 1
    assert u.json()["can_redo"] is True

    r = client.post(f"/api/v1/documents/{doc_id}/redo")
    assert r.status_code == 200
    assert r.json()["document_version"] == 2

    # 7. Export & Download validated PDF
    exp = client.post(f"/api/v1/documents/{doc_id}/exports")
    assert exp.status_code == 200
    assert exp.json()["valid"] is True
    dl = client.get(exp.json()["download_url"])
    assert dl.status_code == 200

    # Verify exported PDF with PDFium
    pdoc = pdfium.PdfDocument(dl.content)
    tp = pdoc[0].get_textpage()
    txt = tp.get_text_range()
    tp.close()
    pdoc.close()
    assert "Status: Ready Review" in txt
    assert "Status: Initial Draft" not in txt

    # 8. Confirm immutable original PDF unchanged
    orig_dl = client.get(f"/api/v1/documents/{doc_id}/original")
    assert hashlib.sha256(orig_dl.content).hexdigest() == orig_sha
