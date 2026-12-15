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


def test_password_unlock_and_rollback_api(client: TestClient) -> None:
    raw = _make_pdf_bytes()
    enc_buf = io.BytesIO()
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        pdf.save(
            enc_buf,
            encryption=pikepdf.Encryption(user="secret123", owner="owner123"),
        )

    up = client.post(
        "/api/v1/documents",
        files={"file": ("locked.pdf", enc_buf.getvalue(), "application/pdf")},
    )
    assert up.status_code == 200
    assert up.json()["locked"] is True
    doc_id = up.json()["id"]

    # Wrong password rejected
    bad = client.post(f"/api/v1/documents/{doc_id}/unlock", json={"password": "wrong"})
    assert bad.status_code == 423

    # Correct password unlocks & analyzes
    ok = client.post(f"/api/v1/documents/{doc_id}/unlock", json={"password": "secret123"})
    assert ok.status_code == 200
    assert ok.json()["page_count"] == 1

    page_res = client.get(f"/api/v1/documents/{doc_id}/pages/0")
    target = page_res.json()["page"]["text_blocks"][0]
    edit = client.post(
        f"/api/v1/documents/{doc_id}/edits",
        json={
            "operation_id": "op-unlock-1",
            "base_document_version": 1,
            "page_index": 0,
            "target_element_id": target["id"],
            "operation_type": "replace_text",
            "payload": {"text": "Unlocked Updated Title"},
        },
    )
    assert edit.status_code == 200

    hist = client.get(f"/api/v1/documents/{doc_id}/edits")
    assert hist.status_code == 200
    assert len(hist.json()["operations"]) == 1

    rb = client.post(f"/api/v1/documents/{doc_id}/rollback", json={"target_version": 1})
    assert rb.status_code == 200
    assert rb.json()["document_version"] == 3


def test_cross_document_copy_and_paste(client: TestClient) -> None:
    from PIL import Image

    pdf_bytes = _make_pdf_bytes()
    doc_a = client.post("/api/v1/documents", files={"file": ("src.pdf", pdf_bytes, "application/pdf")}).json()["id"]
    doc_b = client.post("/api/v1/documents", files={"file": ("dst.pdf", pdf_bytes, "application/pdf")}).json()["id"]

    # Check empty clipboard initially
    assert client.get("/api/v1/clipboard").json()["has_item"] is False

    # 1. Copy text block from doc_a and paste onto doc_b at (140, 220)
    src_page = client.get(f"/api/v1/documents/{doc_a}/pages/0").json()["page"]
    src_tb = next(b for b in src_page["text_blocks"] if "Prototype Design Spec" in b["content"])
    cp_tb = client.post(
        "/api/v1/clipboard/copy",
        json={"document_id": doc_a, "page_index": 0, "element_id": src_tb["id"]},
    )
    assert cp_tb.status_code == 200
    assert cp_tb.json()["item"]["element_type"] == "text_block"

    ps_tb = client.post(
        f"/api/v1/documents/{doc_b}/paste",
        json={"operation_id": "paste-tb-1", "base_document_version": 1, "page_index": 0, "x": 140.0, "y": 220.0},
    )
    assert ps_tb.status_code == 200
    assert ps_tb.json()["document_version"] == 2

    # 2. Insert a table into doc_a, copy it, and paste onto doc_b at (80, 320)
    tbl_res = client.post(
        f"/api/v1/documents/{doc_a}/edits",
        json={
            "operation_id": "add-tbl-src",
            "base_document_version": 1,
            "page_index": 0,
            "operation_type": "insert_table",
            "payload": {"bbox": [72.0, 200.0, 352.0, 272.0]},
        },
    )
    assert tbl_res.status_code == 200
    tbl_id = tbl_res.json()["element_id"]
    cp_tbl = client.post(
        "/api/v1/clipboard/copy",
        json={"document_id": doc_a, "page_index": 0, "element_id": tbl_id},
    )
    assert cp_tbl.status_code == 200
    assert cp_tbl.json()["item"]["element_type"] == "table"

    ps_tbl = client.post(
        f"/api/v1/documents/{doc_b}/paste",
        json={"operation_id": "paste-tbl-1", "base_document_version": 2, "page_index": 0, "x": 80.0, "y": 320.0},
    )
    assert ps_tbl.status_code == 200
    assert ps_tbl.json()["document_version"] == 3

    # 3. Insert an image into doc_a, copy it, and paste onto doc_b at (200, 480)
    img_buf = io.BytesIO()
    Image.new("RGB", (60, 40), color=(37, 99, 235)).save(img_buf, format="PNG")
    up_img = client.post(
        f"/api/v1/documents/{doc_a}/images",
        files={"file": ("sample.png", img_buf.getvalue(), "image/png")},
    )
    assert up_img.status_code == 200
    ins_img = client.post(
        f"/api/v1/documents/{doc_a}/edits",
        json={
            "operation_id": "add-img-src",
            "base_document_version": 2,
            "page_index": 0,
            "operation_type": "insert_image",
            "payload": {"asset_name": up_img.json()["asset_name"], "preserve_aspect_ratio": True},
        },
    )
    assert ins_img.status_code == 200
    img_id = ins_img.json()["element_id"]
    cp_img = client.post(
        "/api/v1/clipboard/copy",
        json={"document_id": doc_a, "page_index": 0, "element_id": img_id},
    )
    assert cp_img.status_code == 200
    assert cp_img.json()["item"]["element_type"] == "image"

    # Even if doc_a is deleted before paste, pasted clipboard still works!
    del_a = client.delete(f"/api/v1/documents/{doc_a}")
    assert del_a.status_code == 200

    ps_img = client.post(
        f"/api/v1/documents/{doc_b}/paste",
        json={"operation_id": "paste-img-1", "base_document_version": 3, "page_index": 0, "x": 200.0, "y": 480.0},
    )
    assert ps_img.status_code == 200
    assert ps_img.json()["document_version"] == 4

    dst_page = client.get(f"/api/v1/documents/{doc_b}/pages/0").json()["page"]
    assert len(dst_page["tables"]) == 1
    assert len(dst_page["images"]) == 1

    # Export doc_b and validate with PDFium
    exp = client.post(f"/api/v1/documents/{doc_b}/exports")
    assert exp.status_code == 200
    assert exp.json()["valid"] is True
    dl = client.get(exp.json()["download_url"])
    pdoc = pdfium.PdfDocument(dl.content)
    tp = pdoc[0].get_textpage()
    txt = tp.get_text_range()
    tp.close()
    pdoc.close()
    assert txt.count("Prototype Design Spec") >= 2
    assert "Header 1" in txt


def _make_shaded_box_pdf_bytes() -> bytes:
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))
    font_dict = pikepdf.Dictionary(Type=pikepdf.Name("/Font"), Subtype=pikepdf.Name("/Type1"), BaseFont=pikepdf.Name("/Helvetica-Bold"))
    page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary({"/F1": font_dict}))
    stream = (
        b"q 0.95 0.96 0.97 rg 0.65 0.72 0.80 RG 1 w 54 780 260 30 re B Q\n"
        b"q 0.11 0.20 0.36 rg BT /F1 10 Tf 1 0 0 1 62 791 Tm (Test laboratory) Tj ET Q\n"
    )
    page.Contents = pdf.make_stream(stream)
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def test_shaded_box_container_growth_scope_and_copy(client: TestClient) -> None:
    up = client.post(
        "/api/v1/documents",
        files={"file": ("banner.pdf", _make_shaded_box_pdf_bytes(), "application/pdf")},
    ).json()
    doc_id = up["id"]
    assert up["file_name"] == "banner.pdf"
    assert client.get(f"/api/v1/documents/{doc_id}").json()["file_name"] == "banner.pdf"

    p0 = client.get(f"/api/v1/documents/{doc_id}/pages/0").json()["page"]
    banner = next(b for b in p0["text_blocks"] if "Test laboratory" in b["content"])
    assert banner["container"] is not None
    orig_cbox = banner["container"]["bbox"]
    assert banner["container"]["fill_color"] is not None
    assert banner["container"]["stroke_color"] is not None

    # 1. Growing text inside banner expands container bbox vertically
    long_text = (
        "Test laboratory accredited under ISO 17025 with expanded multi-line scope "
        "covering electrical safety, EMC immunity, and mechanical fatigue testing."
    )
    ed1 = client.post(
        f"/api/v1/documents/{doc_id}/edits",
        json={
            "operation_id": "grow-box-1",
            "base_document_version": 1,
            "page_index": 0,
            "target_element_id": banner["id"],
            "operation_type": "replace_text",
            "payload": {"text": long_text},
        },
    )
    assert ed1.status_code == 200
    p0_v2 = client.get(f"/api/v1/documents/{doc_id}/pages/0").json()["page"]
    grown = next(b for b in p0_v2["text_blocks"] if b["id"] == banner["id"])
    assert grown["container"]["bbox"][3] > orig_cbox[3]

    # 2. Moving with scope='box' moves both container and inner text together
    cur_cb = grown["container"]["bbox"]
    ed2 = client.post(
        f"/api/v1/documents/{doc_id}/edits",
        json={
            "operation_id": "move-box-2",
            "base_document_version": 2,
            "page_index": 0,
            "target_element_id": banner["id"],
            "operation_type": "move_element",
            "payload": {
                "bbox": [cur_cb[0] + 40, cur_cb[1] + 50, cur_cb[2] + 40, cur_cb[3] + 50],
                "scope": "box",
            },
        },
    )
    assert ed2.status_code == 200
    p0_v3 = client.get(f"/api/v1/documents/{doc_id}/pages/0").json()["page"]
    moved_box = next(b for b in p0_v3["text_blocks"] if b["id"] == banner["id"])
    assert moved_box["container"]["bbox"][0] == pytest.approx(cur_cb[0] + 40, abs=1.0)
    assert moved_box["bbox"][0] == pytest.approx(grown["bbox"][0] + 40, abs=1.0)

    # 3. Moving with scope='content' beyond container expands container around content
    cur_tb = moved_box["bbox"]
    ed3 = client.post(
        f"/api/v1/documents/{doc_id}/edits",
        json={
            "operation_id": "move-content-3",
            "base_document_version": 3,
            "page_index": 0,
            "target_element_id": banner["id"],
            "operation_type": "move_element",
            "payload": {
                "bbox": [cur_tb[0], cur_tb[1] + 80, cur_tb[2], cur_tb[3] + 80],
                "scope": "content",
            },
        },
    )
    assert ed3.status_code == 200
    p0_v4 = client.get(f"/api/v1/documents/{doc_id}/pages/0").json()["page"]
    expanded = next(b for b in p0_v4["text_blocks"] if b["id"] == banner["id"])
    assert expanded["container"]["bbox"][3] >= expanded["bbox"][3]

    # 4. Copy complete box vs copy content only
    cp_box = client.post(
        "/api/v1/clipboard/copy",
        json={"document_id": doc_id, "page_index": 0, "element_id": banner["id"], "copy_scope": "box"},
    )
    assert cp_box.status_code == 200
    assert cp_box.json()["item"]["copy_scope"] == "box"
    ps_box = client.post(
        f"/api/v1/documents/{doc_id}/paste",
        json={"operation_id": "paste-full-box", "base_document_version": 4, "page_index": 0, "x": 60.0, "y": 400.0},
    )
    assert ps_box.status_code == 200
    p0_v5 = client.get(f"/api/v1/documents/{doc_id}/pages/0").json()["page"]
    pasted_full = next(b for b in p0_v5["text_blocks"] if b["id"] == ps_box.json()["element_id"])
    assert pasted_full["container"] is not None

    cp_content = client.post(
        "/api/v1/clipboard/copy",
        json={"document_id": doc_id, "page_index": 0, "element_id": banner["id"], "copy_scope": "content"},
    )
    assert cp_content.status_code == 200
    assert cp_content.json()["item"]["copy_scope"] == "content"
    ps_content = client.post(
        f"/api/v1/documents/{doc_id}/paste",
        json={"operation_id": "paste-content-only", "base_document_version": 5, "page_index": 0, "x": 60.0, "y": 540.0},
    )
    assert ps_content.status_code == 200
    p0_v6 = client.get(f"/api/v1/documents/{doc_id}/pages/0").json()["page"]
    pasted_text_only = next(b for b in p0_v6["text_blocks"] if b["id"] == ps_content.json()["element_id"])
    assert pasted_text_only["container"] is None

    # 5. Export validates cleanly and renders updated boxes + text
    exp = client.post(f"/api/v1/documents/{doc_id}/exports")
    assert exp.status_code == 200
    assert exp.json()["valid"] is True
    dl = client.get(exp.json()["download_url"])
    pdoc = pdfium.PdfDocument(dl.content)
    tp = pdoc[0].get_textpage()
    txt = tp.get_text_range()
    tp.close()
    pdoc.close()
    assert "ISO 17025" in txt


def test_list_documents_filtered_by_ids(client: TestClient) -> None:
    pdf_bytes = _make_pdf_bytes()
    id_a = client.post("/api/v1/documents", files={"file": ("user_a.pdf", pdf_bytes, "application/pdf")}).json()["id"]
    id_b = client.post("/api/v1/documents", files={"file": ("user_b.pdf", pdf_bytes, "application/pdf")}).json()["id"]

    only_a = client.get(f"/api/v1/documents?ids={id_a}").json()
    assert [d["id"] for d in only_a] == [id_a]

    empty_res = client.get("/api/v1/documents?ids=").json()
    assert empty_res == []

    both = client.get(f"/api/v1/documents?ids={id_a},{id_b}").json()
    assert {d["id"] for d in both} == {id_a, id_b}


