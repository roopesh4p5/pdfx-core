"""OCR adapters (macOS Vision & Tesseract) and IR conversion for scanned PDFs."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Protocol

from PIL import Image, ImageEnhance, ImageOps

from pdfx.adapters.pypdfium_renderer import PyPdfiumRenderer
from pdfx.exceptions import PdfxError
from pdfx.geometry.transforms import ir_bbox_to_pdf
from pdfx.ir.models import (
    BBox,
    ConfidenceScores,
    ExtractedTextStyle,
    InferredTextStyle,
    PageIR,
    TextBlockElement,
    TextLine,
    TextSpan,
    TextStyle,
)


@dataclass
class OcrObservation:
    text: str
    bbox_norm: tuple  # (x0, y0, x1, y1) in top-left normalized [0..1]
    confidence: float


class OcrAdapter(Protocol):
    def recognize(self, image_path: Path, languages: Optional[List[str]] = None) -> List[OcrObservation]:
        ...


_VISION_SWIFT_SRC = r"""
import Foundation
import Vision
import ImageIO

let args = CommandLine.arguments
if args.count < 2 { exit(2) }
let imgPath = args[1]
let langs = args.count >= 3 ? args[2].split(separator: ",").map(String.init) : ["en-US"]

let url = URL(fileURLWithPath: imgPath) as CFURL
guard let src = CGImageSourceCreateWithURL(url, nil),
      let cgImg = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
    fputs("Failed to load image\n", stderr)
    exit(3)
}

var resultsList: [[String: Any]] = []
let request = VNRecognizeTextRequest { req, err in
    if let err = err {
        fputs("OCR error: \(err)\n", stderr)
        return
    }
    guard let obsList = req.results as? [VNRecognizedTextObservation] else { return }
    for obs in obsList {
        guard let top = obs.topCandidates(1).first else { continue }
        let box = obs.boundingBox
        // Convert Vision bottom-left [0..1] to top-left [0..1]
        let x0 = Double(box.origin.x)
        let x1 = Double(box.origin.x + box.size.width)
        let y0 = Double(1.0 - box.origin.y - box.size.height)
        let y1 = Double(1.0 - box.origin.y)
        resultsList.append([
            "text": top.string,
            "confidence": Double(top.confidence),
            "bbox": [x0, y0, x1, y1]
        ])
    }
}
request.recognitionLevel = .accurate
request.usesLanguageCorrection = false
request.recognitionLanguages = langs

let handler = VNImageRequestHandler(cgImage: cgImg, options: [:])
do {
    try handler.perform([request])
    let data = try JSONSerialization.data(withJSONObject: resultsList, options: [])
    if let jsonStr = String(data: data, encoding: .utf8) {
        print(jsonStr)
    }
} catch {
    fputs("Perform error: \(error)\n", stderr)
    exit(4)
}
"""


class MacOsVisionOcrAdapter:
    """Uses built-in macOS Vision framework via a cached Swift/ImageIO helper binary."""

    BIN_PATH = Path("/tmp/pdfx_vision_ocr_bin_v2")
    SRC_PATH = Path("/tmp/pdfx_vision_ocr_v2.swift")

    def _ensure_binary(self) -> Path:
        if self.BIN_PATH.exists():
            return self.BIN_PATH
        if not shutil.which("swiftc"):
            raise PdfxError("UNSUPPORTED_PDF_FEATURE", "swiftc not available for Vision OCR.", status_code=501)
        self.SRC_PATH.write_text(_VISION_SWIFT_SRC, encoding="utf-8")
        cache_dir = Path("/tmp/swift_mod_cache")
        cache_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [
                "swiftc",
                "-O",
                "-module-cache-path",
                str(cache_dir),
                str(self.SRC_PATH),
                "-o",
                str(self.BIN_PATH),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode != 0:
            raise PdfxError("INTERNAL_ERROR", f"Failed to compile Vision OCR helper: {proc.stderr}", status_code=500)
        return self.BIN_PATH

    def recognize(self, image_path: Path, languages: Optional[List[str]] = None) -> List[OcrObservation]:
        bin_path = self._ensure_binary()
        lang_arg = ",".join(languages or ["en-US"])
        proc = subprocess.run(
            [str(bin_path), str(image_path), lang_arg],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode != 0:
            raise PdfxError("INTERNAL_ERROR", f"Vision OCR execution failed: {proc.stderr}", status_code=500)
        raw = json.loads(proc.stdout or "[]")
        return [
            OcrObservation(
                text=str(item["text"]),
                bbox_norm=tuple(float(v) for v in item["bbox"]),
                confidence=float(item["confidence"]),
            )
            for item in raw
            if str(item.get("text", "")).strip()
        ]


class TesseractOcrAdapter:
    """Fallback adapter when Tesseract CLI is available on PATH."""

    def recognize(self, image_path: Path, languages: Optional[List[str]] = None) -> List[OcrObservation]:
        if not shutil.which("tesseract"):
            raise PdfxError("UNSUPPORTED_PDF_FEATURE", "Tesseract is not installed.", status_code=501)
        lang = "+".join(languages or ["eng"])
        with Image.open(image_path) as img:
            w, h = img.size
        proc = subprocess.run(
            ["tesseract", str(image_path), "stdout", "-l", lang, "tsv"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode != 0:
            raise PdfxError("INTERNAL_ERROR", f"Tesseract failed: {proc.stderr}", status_code=500)
        obs: List[OcrObservation] = []
        lines = proc.stdout.splitlines()
        for row in lines[1:]:
            cols = row.split("\t")
            if len(cols) < 12:
                continue
            txt = cols[11].strip()
            conf = float(cols[10]) / 100.0 if cols[10] != "-1" else 0.0
            if not txt:
                continue
            left, top, bw, bh = float(cols[6]), float(cols[7]), float(cols[8]), float(cols[9])
            obs.append(
                OcrObservation(
                    text=txt,
                    bbox_norm=(left / w, top / h, (left + bw) / w, (top + bh) / h),
                    confidence=max(0.0, min(1.0, conf)),
                )
            )
        return obs


class RapidOcrAdapter:
    """In-process CPU ONNX OCR adapter (Apache-2.0) with line boxes & confidence scores."""

    _engine = None

    def _get_engine(self):  # type: ignore[no-untyped-def]
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR

            self._engine = RapidOCR()
        return self._engine

    def recognize(self, image_path: Path, languages: Optional[List[str]] = None) -> List[OcrObservation]:
        with Image.open(image_path) as img:
            w, h = img.size
        engine = self._get_engine()
        result, _ = engine(str(image_path))
        if not result:
            return []
        obs: List[OcrObservation] = []
        for item in result:
            box_pts, text, conf = item
            xs = [float(p[0]) for p in box_pts]
            ys = [float(p[1]) for p in box_pts]
            obs.append(
                OcrObservation(
                    text=str(text),
                    bbox_norm=(min(xs) / w, min(ys) / h, max(xs) / w, max(ys) / h),
                    confidence=max(0.0, min(1.0, float(conf))),
                )
            )
        return obs


def get_default_ocr_adapter() -> OcrAdapter:
    try:
        import rapidocr_onnxruntime  # noqa: F401

        return RapidOcrAdapter()
    except ImportError:
        pass
    if shutil.which("tesseract"):
        return TesseractOcrAdapter()
    if shutil.which("swiftc") and os.uname().sysname == "Darwin":
        return MacOsVisionOcrAdapter()
    raise PdfxError(
        "UNSUPPORTED_PDF_FEATURE",
        "No supported OCR engine (RapidOCR, Tesseract, or macOS Vision) is available.",
        status_code=501,
    )


def run_ocr_on_page(
    pdf_path: Path,
    page: PageIR,
    dpi: int = 200,
    languages: Optional[List[str]] = None,
    adapter: Optional[OcrAdapter] = None,
) -> PageIR:
    """Render page, preprocess contrast/orientation, run OCR, and populate ocr_editable blocks."""
    ocr = adapter or get_default_ocr_adapter()
    renderer = PyPdfiumRenderer()
    scale = max(1.0, dpi / 72.0)
    png_bytes = renderer.render_page_png(pdf_path, page.index, scale=scale)

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        with Image.open(io.BytesIO(png_bytes)) as img:
            img = ImageOps.exif_transpose(img).convert("RGB")
            img = ImageEnhance.Contrast(img).enhance(1.15)
            img.save(tmp_path, format="PNG")
        observations = ocr.recognize(tmp_path, languages=languages)
    finally:
        tmp_path.unlink(missing_ok=True)

    vw = page.geometry.visual_width
    vh = page.geometry.visual_height
    # Replace prior OCR blocks (preserving native text blocks)
    page.text_blocks = [b for b in page.text_blocks if b.source_type != "ocr"]

    for idx, ob in enumerate(observations):
        x0 = round(max(0.0, ob.bbox_norm[0] * vw), 2)
        y0 = round(max(0.0, ob.bbox_norm[1] * vh), 2)
        x1 = round(min(vw, ob.bbox_norm[2] * vw), 2)
        y1 = round(min(vh, ob.bbox_norm[3] * vh), 2)
        if x1 <= x0 or y1 <= y0:
            continue
        bbox: BBox = (x0, y0, x1, y1)
        est_fs = round(max(8.0, min(48.0, (y1 - y0) * 0.8)), 1)
        style = TextStyle(
            extracted=ExtractedTextStyle(font_name="Helvetica", font_size=est_fs, fill_color="#000000"),
            inferred=InferredTextStyle(font_family_fallback="Helvetica", alignment="left", line_height=est_fs * 1.2),
        )
        warnings = ["OCR text is inferred from raster image, not original PDF text."]
        if ob.confidence < 0.78:
            warnings.append(f"Low OCR confidence ({ob.confidence * 100:.0f}%) — review carefully.")

        raw_pdf = ir_bbox_to_pdf(bbox, page.geometry)
        page.text_blocks.append(
            TextBlockElement(
                id=f"{page.id}-ocr-{idx}-{uuid.uuid4().hex[:5]}",
                page_id=page.id,
                source_type="ocr",
                editability="ocr_editable",
                layout_policy="fixed",
                role="ocr_region",
                bbox=bbox,
                raw_pdf_bbox=raw_pdf,
                content=ob.text,
                lines=[
                    TextLine(
                        id=uuid.uuid4().hex,
                        text=ob.text,
                        bbox=bbox,
                        raw_pdf_bbox=raw_pdf,
                        baseline_y=y1,
                        spans=[
                            TextSpan(
                                id=uuid.uuid4().hex,
                                text=ob.text,
                                bbox=bbox,
                                raw_pdf_bbox=raw_pdf,
                                baseline_y=y1,
                                style=style,
                            )
                        ],
                    )
                ],
                style=style,
                confidence=ConfidenceScores(
                    overall=round(ob.confidence, 3),
                    text=round(ob.confidence, 3),
                    geometry=0.85,
                    font=0.35,
                    reading_order=0.8,
                ),
                warnings=warnings,
            )
        )

    page.ocr_completed = True
    return page
