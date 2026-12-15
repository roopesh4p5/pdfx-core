import type { BBox, TextBlockElement } from "../types/ir";

export interface ViewportRect {
  left: number;
  top: number;
  width: number;
  height: number;
}

/**
 * Convert canonical IR top-left visual coordinates (points) to CSS pixel coordinates
 * aligned with the PDF.js rendered canvas at `scale`.
 */
export function irBboxToViewportRect(bbox: BBox, scale: number): ViewportRect {
  const [x0, y0, x1, y1] = bbox;
  return {
    left: x0 * scale,
    top: y0 * scale,
    width: Math.max(4, (x1 - x0) * scale),
    height: Math.max(4, (y1 - y0) * scale),
  };
}

/**
 * Convert a browser CSS pixel point on the page canvas back to canonical IR points.
 */
export function viewportPointToIr(xPx: number, yPx: number, scale: number): [number, number] {
  const s = scale || 1;
  return [xPx / s, yPx / s];
}

export interface DraftTextPreview {
  elementId: string;
  text: string;
  fontSize: number;
  fontWeight: "normal" | "bold";
}

/**
 * Estimate live text & enclosing container bboxes while the user types or adjusts font size,
 * so shaded/bordered boxes react in real time before clicking Apply Edit.
 */
export function estimatePreviewBboxes(
  block: TextBlockElement,
  draft: DraftTextPreview,
  pageWidth: number,
): { textBbox: BBox; containerBbox: BBox | null; changed: boolean } {
  const origW = Math.max(20, block.bbox[2] - block.bbox[0]);
  const origFs = block.style.extracted.font_size ?? 12;
  const origWeight = block.style.extracted.font_weight === "bold" ? "bold" : "normal";
  if (draft.text === block.content && draft.fontSize === origFs && draft.fontWeight === origWeight) {
    return {
      textBbox: block.bbox,
      containerBbox: block.container ? block.container.bbox : null,
      changed: false,
    };
  }

  const fs = Math.max(6, draft.fontSize || 12);
  const lh =
    block.style.inferred.line_height && fs === origFs
      ? block.style.inferred.line_height
      : fs * 1.25;
  const charW = fs * (draft.fontWeight === "bold" ? 0.56 : 0.52);

  let padL = 8;
  let padR = 8;
  let padB = 6;
  let wrapW = origW;

  if (block.container) {
    const c = block.container.bbox;
    padL = Math.max(4, block.bbox[0] - c[0]);
    const rawPadR = Math.max(4, c[2] - block.bbox[2]);
    padB = Math.max(3, c[3] - block.bbox[3]);
    padR = Math.min(rawPadR, Math.max(8, padL));
    wrapW = Math.max(origW, c[2] - c[0] - padL - padR);
  } else {
    const singleW = draft.text.replace(/\n/g, " ").length * charW;
    const availW = Math.max(origW, pageWidth - 36);
    wrapW =
      block.content.includes("\n") || draft.text.includes("\n")
        ? origW
        : Math.min(availW, Math.max(origW, singleW));
  }

  const maxChars = Math.max(4, Math.floor(wrapW / Math.max(1, charW)));
  const wrappedLines: string[] = [];
  for (const para of draft.text.split("\n")) {
    const words = para.trim().split(/\s+/).filter(Boolean);
    if (words.length === 0) {
      wrappedLines.push("");
      continue;
    }
    let current = "";
    for (const w of words) {
      const candidate = current ? `${current} ${w}` : w;
      if (candidate.length <= maxChars) {
        current = candidate;
      } else {
        if (current) wrappedLines.push(current);
        current = w;
      }
    }
    if (current) wrappedLines.push(current);
  }
  if (wrappedLines.length === 0) wrappedLines.push("");

  const maxLineW = Math.max(...wrappedLines.map((l) => l.length * charW), 20);
  const contentW = block.container
    ? wrappedLines.length === 1
      ? Math.max(maxLineW, Math.min(wrapW, origW))
      : Math.max(wrapW, maxLineW)
    : Math.max(wrapW, maxLineW);

  const tx1 = Number(Math.min(pageWidth - 18, Math.max(block.bbox[0] + 10, block.bbox[0] + contentW)).toFixed(2));
  const ty1 = Number((block.bbox[1] + Math.max(fs * 1.2, wrappedLines.length * lh)).toFixed(2));
  const textBbox: BBox = [block.bbox[0], block.bbox[1], tx1, ty1];

  let containerBbox: BBox | null = null;
  if (block.container) {
    const c = block.container.bbox;
    const baseC = block.container.original_bbox ?? c;
    const baseW = baseC[2] - baseC[0];
    const baseH = baseC[3] - baseC[1];
    const cx1 = Number(Math.max(c[0] + baseW, tx1 + padR).toFixed(2));
    const cy1 = Number(Math.max(c[1] + baseH, ty1 + padB).toFixed(2));
    containerBbox = [c[0], c[1], cx1, cy1];
  }

  return { textBbox, containerBbox, changed: true };
}
