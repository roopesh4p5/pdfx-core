import React, { useEffect, useRef, useState } from "react";
import * as pdfjsLib from "pdfjs-dist";
import pdfWorkerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";

import type { AnyPageElement, BBox, PageIR, TextBlockElement } from "../types/ir";
import { estimatePreviewBboxes, irBboxToViewportRect, viewportPointToIr, type DraftTextPreview } from "../utils/geometry";

pdfjsLib.GlobalWorkerOptions.workerSrc = pdfWorkerUrl;

interface PdfPageCanvasProps {
  pdfUrl: string;
  pageIndex: number;
  pageIr: PageIR | null;
  scale: number;
  selectedId: string | null;
  selectionScope: "box" | "content";
  draftTextPreview?: DraftTextPreview | null;
  insertMode: "none" | "text" | "table" | "paste";
  pasteGhost?: {
    width: number;
    height: number;
    label: string;
    copyScope?: "box" | "content";
    fillColor?: string | null;
    strokeColor?: string | null;
  } | null;
  moveResizeMode: boolean;
  showOverlays: boolean;
  onSelectElement: (element: AnyPageElement | null, scope?: "box" | "content") => void;
  onInsertAtPoint: (kind: "text" | "table" | "paste", irX: number, irY: number) => void;
  onCommitElementGeometry: (
    element: AnyPageElement,
    newBbox: BBox,
    isMoveOnly: boolean,
    scope: "box" | "content",
  ) => void;
}

type DragKind = "move" | "resize-e" | "resize-se" | "resize-s";

interface DragState {
  element: AnyPageElement;
  kind: DragKind;
  scope: "box" | "content";
  startClientX: number;
  startClientY: number;
  origBbox: BBox;
  currentBbox: BBox;
  moved: boolean;
}

export const PdfPageCanvas: React.FC<PdfPageCanvasProps> = ({
  pdfUrl,
  pageIndex,
  pageIr,
  scale,
  selectedId,
  selectionScope,
  draftTextPreview,
  insertMode,
  pasteGhost,
  moveResizeMode,
  showOverlays,
  onSelectElement,
  onInsertAtPoint,
  onCommitElementGeometry,
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const cachedDocRef = useRef<{ url: string; doc: pdfjsLib.PDFDocumentProxy; task: pdfjsLib.PDFDocumentLoadingTask } | null>(null);
  const [viewportSize, setViewportSize] = useState<{ width: number; height: number }>({
    width: pageIr ? pageIr.geometry.visual_width * scale : 612 * scale,
    height: pageIr ? pageIr.geometry.visual_height * scale : 792 * scale,
  });
  const [renderError, setRenderError] = useState<string | null>(null);
  const [drag, setDrag] = useState<DragState | null>(null);
  const [pendingBox, setPendingBox] = useState<{
    id: string;
    bbox: BBox;
    origBbox: BBox;
    scope: "box" | "content";
    kind: DragKind;
  } | null>(null);
  const [hoverIrPt, setHoverIrPt] = useState<[number, number] | null>(null);
  const dragRef = useRef<DragState | null>(null);

  // Clear optimistic pendingBox once fresh pageIr arrives
  useEffect(() => {
    setPendingBox(null);
  }, [pageIr]);

  useEffect(() => {
    if (insertMode !== "paste") setHoverIrPt(null);
  }, [insertMode]);

  // Clean up cached PDFDocumentProxy on unmount
  useEffect(() => {
    return () => {
      cachedDocRef.current?.task.destroy();
      cachedDocRef.current = null;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    let renderTask: pdfjsLib.RenderTask | null = null;

    async function render() {
      setRenderError(null);
      try {
        let pdf: pdfjsLib.PDFDocumentProxy;
        if (cachedDocRef.current && cachedDocRef.current.url === pdfUrl) {
          pdf = cachedDocRef.current.doc;
        } else {
          cachedDocRef.current?.task.destroy();
          const task = pdfjsLib.getDocument(pdfUrl);
          pdf = await task.promise;
          if (cancelled) {
            task.destroy();
            return;
          }
          cachedDocRef.current = { url: pdfUrl, doc: pdf, task };
        }

        const page = await pdf.getPage(pageIndex + 1);
        if (cancelled) return;

        const vp = page.getViewport({ scale });
        const dpr = window.devicePixelRatio || 1;
        const targetW = Math.floor(vp.width * dpr);
        const targetH = Math.floor(vp.height * dpr);

        // Double-buffer: render to offscreen canvas so visible canvas never flashes blank
        const offscreen = document.createElement("canvas");
        offscreen.width = targetW;
        offscreen.height = targetH;
        const offCtx = offscreen.getContext("2d");
        if (!offCtx) return;
        offCtx.setTransform(dpr, 0, 0, dpr, 0, 0);

        renderTask = page.render({ canvasContext: offCtx, viewport: vp });
        await renderTask.promise;
        if (cancelled) return;

        const canvas = canvasRef.current;
        if (!canvas) return;
        if (canvas.width !== targetW || canvas.height !== targetH) {
          canvas.width = targetW;
          canvas.height = targetH;
        }
        canvas.style.width = `${vp.width}px`;
        canvas.style.height = `${vp.height}px`;
        setViewportSize({ width: vp.width, height: vp.height });

        const ctx = canvas.getContext("2d");
        if (!ctx) return;
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.clearRect(0, 0, targetW, targetH);
        ctx.drawImage(offscreen, 0, 0);
      } catch (err) {
        if (!cancelled) {
          setRenderError(err instanceof Error ? err.message : "Failed to render PDF page");
        }
      }
    }

    render();
    return () => {
      cancelled = true;
      renderTask?.cancel();
    };
  }, [pdfUrl, pageIndex, scale]);

  useEffect(() => {
    if (!drag) return;
    const handleMouseMove = (e: MouseEvent) => {
      const d = dragRef.current;
      if (!d) return;
      const dxPx = e.clientX - d.startClientX;
      const dyPx = e.clientY - d.startClientY;
      if (!d.moved && Math.hypot(dxPx, dyPx) < 3) return;
      const dxPt = dxPx / scale;
      const dyPt = dyPx / scale;
      const [ox0, oy0, ox1, oy1] = d.origBbox;
      const pageW = pageIr?.geometry.visual_width ?? 612;
      const pageH = pageIr?.geometry.visual_height ?? 792;
      let nx0 = ox0;
      let ny0 = oy0;
      let nx1 = ox1;
      let ny1 = oy1;

      if (d.kind === "move") {
        const w = ox1 - ox0;
        const h = oy1 - oy0;
        nx0 = Math.max(0, Math.min(pageW - w, ox0 + dxPt));
        ny0 = Math.max(0, Math.min(pageH - h, oy0 + dyPt));
        nx1 = nx0 + w;
        ny1 = ny0 + h;
      } else if (d.kind === "resize-e") {
        nx1 = Math.max(ox0 + 24, Math.min(pageW, ox1 + dxPt));
      } else if (d.kind === "resize-s") {
        ny1 = Math.max(oy0 + 14, Math.min(pageH, oy1 + dyPt));
      } else {
        nx1 = Math.max(ox0 + 24, Math.min(pageW, ox1 + dxPt));
        ny1 = Math.max(oy0 + 14, Math.min(pageH, oy1 + dyPt));
      }

      const next: DragState = {
        ...d,
        moved: true,
        currentBbox: [
          Number(nx0.toFixed(2)),
          Number(ny0.toFixed(2)),
          Number(nx1.toFixed(2)),
          Number(ny1.toFixed(2)),
        ],
      };
      dragRef.current = next;
      setDrag(next);
    };

    const handleMouseUp = () => {
      const d = dragRef.current;
      dragRef.current = null;
      setDrag(null);
      if (d && d.moved) {
        // Keep box visually at drop coordinates until fresh IR lands
        setPendingBox({
          id: d.element.id,
          bbox: d.currentBbox,
          origBbox: d.origBbox,
          scope: d.scope,
          kind: d.kind,
        });
        onCommitElementGeometry(d.element, d.currentBbox, d.kind === "move", d.scope);
      }
    };

    window.addEventListener("mousemove", handleMouseMove);
    window.addEventListener("mouseup", handleMouseUp);
    return () => {
      window.removeEventListener("mousemove", handleMouseMove);
      window.removeEventListener("mouseup", handleMouseUp);
    };
  }, [drag !== null, scale, pageIr, onCommitElementGeometry]);

  const startDrag = (
    e: React.MouseEvent,
    el: AnyPageElement,
    kind: DragKind,
    scope: "box" | "content" = "box",
  ) => {
    if (!moveResizeMode || insertMode !== "none") return;
    if (el.type !== "text_block" && el.type !== "image" && el.type !== "table") return;
    e.stopPropagation();
    e.preventDefault();
    const effectiveScope: "box" | "content" = el.type === "text_block" && el.container ? scope : "box";
    onSelectElement(el, effectiveScope);
    const startBox =
      el.type === "text_block" && el.container && effectiveScope === "box" ? el.container.bbox : el.bbox;
    const initial: DragState = {
      element: el,
      kind,
      scope: effectiveScope,
      startClientX: e.clientX,
      startClientY: e.clientY,
      origBbox: startBox,
      currentBbox: startBox,
      moved: false,
    };
    dragRef.current = initial;
    setDrag(initial);
  };

  const handleOverlayClick = (e: React.MouseEvent<HTMLDivElement>) => {
    if (insertMode === "none") {
      onSelectElement(null);
      return;
    }
    const rect = e.currentTarget.getBoundingClientRect();
    const xPx = e.clientX - rect.left;
    const yPx = e.clientY - rect.top;
    const [irX, irY] = viewportPointToIr(xPx, yPx, scale);
    onInsertAtPoint(insertMode, irX, irY);
  };

  const visibleOverlays = showOverlays || moveResizeMode;

  const getDisplayBbox = (el: AnyPageElement): BBox => {
    if (drag && drag.element.id === el.id) return drag.currentBbox;
    if (pendingBox && pendingBox.id === el.id) return pendingBox.bbox;
    return el.bbox;
  };

  const getTextBlockDisplayBoxes = (
    block: TextBlockElement,
  ): { textBbox: BBox; containerBbox: BBox | null; previewChanged: boolean } => {
    const activeTransform =
      drag && drag.element.id === block.id
        ? { bbox: drag.currentBbox, origBbox: drag.origBbox, scope: drag.scope, kind: drag.kind }
        : pendingBox && pendingBox.id === block.id
          ? pendingBox
          : null;

    if (activeTransform) {
      if (block.container && activeTransform.scope === "box") {
        const cb = activeTransform.bbox;
        const ob = activeTransform.origBbox;
        const dx = cb[0] - ob[0];
        const dy = cb[1] - ob[1];
        if (activeTransform.kind === "move") {
          return {
            textBbox: [block.bbox[0] + dx, block.bbox[1] + dy, block.bbox[2] + dx, block.bbox[3] + dy],
            containerBbox: cb,
            previewChanged: true,
          };
        }
        const padL = Math.max(4, block.bbox[0] - block.container.bbox[0]);
        const padT = Math.max(3, block.bbox[1] - block.container.bbox[1]);
        const innerW = Math.max(20, cb[2] - cb[0] - padL * 2);
        const innerH = Math.max(12, block.bbox[3] - block.bbox[1]);
        return {
          textBbox: [cb[0] + padL, cb[1] + padT, Math.min(cb[2] - 4, cb[0] + padL + innerW), cb[1] + padT + innerH],
          containerBbox: cb,
          previewChanged: true,
        };
      }
      const tb = activeTransform.bbox;
      if (block.container) {
        const c = block.container.bbox;
        return {
          textBbox: tb,
          containerBbox: [
            Math.min(c[0], tb[0] - 8),
            Math.min(c[1], tb[1] - 6),
            Math.max(c[2], tb[2] + 8),
            Math.max(c[3], tb[3] + 6),
          ],
          previewChanged: true,
        };
      }
      return { textBbox: tb, containerBbox: null, previewChanged: true };
    }

    if (draftTextPreview && draftTextPreview.elementId === block.id) {
      const est = estimatePreviewBboxes(block, draftTextPreview, pageIr?.geometry.visual_width ?? 612);
      return { textBbox: est.textBbox, containerBbox: est.containerBbox, previewChanged: est.changed };
    }

    return {
      textBbox: block.bbox,
      containerBbox: block.container ? block.container.bbox : null,
      previewChanged: false,
    };
  };

  return (
    <div
      className={`pdf-page-stage ${moveResizeMode ? "move-resize-active" : ""}`}
      style={{
        width: `${viewportSize.width}px`,
        height: `${viewportSize.height}px`,
        cursor: insertMode !== "none" ? "crosshair" : "default",
      }}
    >
      <canvas ref={canvasRef} className="pdf-canvas" />
      {renderError && <div className="render-error">{renderError}</div>}

      <div
        className={`overlay-layer ${insertMode !== "none" ? "insert-mode" : ""}`}
        onClick={handleOverlayClick}
        onMouseMove={(e) => {
          if (insertMode !== "paste") return;
          const rect = e.currentTarget.getBoundingClientRect();
          setHoverIrPt(viewportPointToIr(e.clientX - rect.left, e.clientY - rect.top, scale));
        }}
        onMouseLeave={() => {
          if (insertMode === "paste") setHoverIrPt(null);
        }}
      >
        {insertMode === "paste" && pasteGhost && hoverIrPt && (
          <div
            className={`paste-ghost-box ${pasteGhost.copyScope === "box" && (pasteGhost.fillColor || pasteGhost.strokeColor) ? "with-container" : ""}`}
            style={{
              left: `${hoverIrPt[0] * scale}px`,
              top: `${hoverIrPt[1] * scale}px`,
              width: `${Math.max(24, pasteGhost.width * scale)}px`,
              height: `${Math.max(16, pasteGhost.height * scale)}px`,
              ...(pasteGhost.copyScope === "box" && pasteGhost.fillColor
                ? { backgroundColor: pasteGhost.fillColor, opacity: 0.85 }
                : {}),
              ...(pasteGhost.copyScope === "box" && pasteGhost.strokeColor
                ? { borderColor: pasteGhost.strokeColor }
                : {}),
            }}
          >
            <span className="paste-ghost-label">Click to paste ({pasteGhost.label})</span>
          </div>
        )}
        {visibleOverlays &&
          pageIr?.text_blocks.map((block) => {
            const { textBbox, containerBbox, previewChanged } = getTextBlockDisplayBoxes(block);
            const r = irBboxToViewportRect(textBbox, scale);
            const cr = containerBbox ? irBboxToViewportRect(containerBbox, scale) : null;
            const isSelected = block.id === selectedId;
            const boxSelected = isSelected && block.container != null && selectionScope === "box";
            const contentSelected = isSelected && (!block.container || selectionScope === "content");
            const lowConf = block.source_type === "ocr" && block.confidence.text < 0.78;
            return (
              <React.Fragment key={block.id}>
                {cr && block.container && (
                  <div
                    role="button"
                    tabIndex={0}
                    aria-label={`Shaded box: ${block.content.slice(0, 40)}`}
                    title="Click box area to select complete box (shade + border + text)"
                    className={`ir-box ir-container-box ${boxSelected ? "selected" : ""} ${previewChanged ? "preview-active" : ""} ${moveResizeMode ? "draggable" : ""}`}
                    style={{
                      left: `${cr.left}px`,
                      top: `${cr.top}px`,
                      width: `${cr.width}px`,
                      height: `${cr.height}px`,
                      ...(previewChanged && block.container.fill_color
                        ? { backgroundColor: block.container.fill_color, opacity: 0.72 }
                        : {}),
                      ...(previewChanged && block.container.stroke_color
                        ? { borderColor: block.container.stroke_color }
                        : {}),
                    }}
                    onMouseDown={(ev) => startDrag(ev, block, "move", "box")}
                    onClick={(ev) => {
                      ev.stopPropagation();
                      if (insertMode === "none") onSelectElement(block, "box");
                    }}
                  >
                    {boxSelected && <span className="scope-pill">Complete Box</span>}
                    {moveResizeMode && boxSelected && (
                      <>
                        <span className="resize-handle handle-e" onMouseDown={(ev) => startDrag(ev, block, "resize-e", "box")} />
                        <span className="resize-handle handle-s" onMouseDown={(ev) => startDrag(ev, block, "resize-s", "box")} />
                        <span className="resize-handle handle-se" onMouseDown={(ev) => startDrag(ev, block, "resize-se", "box")} />
                      </>
                    )}
                  </div>
                )}
                <div
                  role="button"
                  tabIndex={0}
                  aria-label={`Text block: ${block.content.slice(0, 40)}`}
                  title={block.container ? "Click text to select content only" : undefined}
                  className={`ir-box ir-text-box ${block.editability} ${block.container ? "in-container" : ""} ${lowConf ? "low-conf" : ""} ${contentSelected ? "selected" : ""} ${previewChanged ? "preview-active" : ""} ${moveResizeMode ? "draggable" : ""}`}
                  style={{
                    left: `${r.left}px`,
                    top: `${r.top}px`,
                    width: `${r.width}px`,
                    height: `${r.height}px`,
                  }}
                  onMouseDown={(ev) => startDrag(ev, block, "move", block.container ? "content" : "box")}
                  onClick={(ev) => {
                    ev.stopPropagation();
                    if (insertMode === "none") {
                      onSelectElement(block, block.container ? "content" : "box");
                    }
                  }}
                >
                  {contentSelected && block.container && <span className="scope-pill content">Content Only</span>}
                  {moveResizeMode && contentSelected && (
                    <>
                      <span className="resize-handle handle-e" onMouseDown={(ev) => startDrag(ev, block, "resize-e", block.container ? "content" : "box")} />
                      <span className="resize-handle handle-s" onMouseDown={(ev) => startDrag(ev, block, "resize-s", block.container ? "content" : "box")} />
                      <span className="resize-handle handle-se" onMouseDown={(ev) => startDrag(ev, block, "resize-se", block.container ? "content" : "box")} />
                    </>
                  )}
                </div>
              </React.Fragment>
            );
          })}

        {visibleOverlays &&
          pageIr?.tables.map((tbl) => {
            const box = getDisplayBbox(tbl);
            const r = irBboxToViewportRect(box, scale);
            const isSelected = tbl.id === selectedId;
            return (
              <div
                key={tbl.id}
                role="button"
                tabIndex={0}
                aria-label={`Table ${tbl.row_count}x${tbl.col_count}`}
                className={`ir-box ir-table-box ${isSelected ? "selected" : ""} ${moveResizeMode ? "draggable" : ""}`}
                style={{
                  left: `${r.left}px`,
                  top: `${r.top}px`,
                  width: `${r.width}px`,
                  height: `${r.height}px`,
                }}
                onMouseDown={(ev) => startDrag(ev, tbl, "move")}
                onClick={(ev) => {
                  ev.stopPropagation();
                  if (insertMode === "none") onSelectElement(tbl);
                }}
              >
                {moveResizeMode && isSelected && (
                  <>
                    <span className="resize-handle handle-e" onMouseDown={(ev) => startDrag(ev, tbl, "resize-e")} />
                    <span className="resize-handle handle-s" onMouseDown={(ev) => startDrag(ev, tbl, "resize-s")} />
                    <span className="resize-handle handle-se" onMouseDown={(ev) => startDrag(ev, tbl, "resize-se")} />
                  </>
                )}
              </div>
            );
          })}

        {visibleOverlays &&
          pageIr?.images.map((img) => {
            const box = getDisplayBbox(img);
            const r = irBboxToViewportRect(box, scale);
            const isSelected = img.id === selectedId;
            return (
              <div
                key={img.id}
                role="button"
                tabIndex={0}
                aria-label="Image element"
                className={`ir-box ir-image-box ${isSelected ? "selected" : ""} ${moveResizeMode ? "draggable" : ""}`}
                style={{
                  left: `${r.left}px`,
                  top: `${r.top}px`,
                  width: `${r.width}px`,
                  height: `${r.height}px`,
                }}
                onMouseDown={(ev) => startDrag(ev, img, "move")}
                onClick={(ev) => {
                  ev.stopPropagation();
                  if (insertMode === "none") onSelectElement(img);
                }}
              >
                {moveResizeMode && isSelected && (
                  <span className="resize-handle handle-se" onMouseDown={(ev) => startDrag(ev, img, "resize-se")} />
                )}
              </div>
            );
          })}

        {visibleOverlays &&
          pageIr?.links.map((lnk) => {
            const r = irBboxToViewportRect(lnk.bbox, scale);
            const isSelected = lnk.id === selectedId;
            return (
              <button
                key={lnk.id}
                type="button"
                aria-label={`Link: ${lnk.uri ?? "internal"}`}
                className={`ir-box ir-link-box ${isSelected ? "selected" : ""}`}
                style={{
                  left: `${r.left}px`,
                  top: `${r.top}px`,
                  width: `${r.width}px`,
                  height: `${r.height}px`,
                }}
                onClick={(ev) => {
                  ev.stopPropagation();
                  if (insertMode === "none") onSelectElement(lnk);
                }}
              />
            );
          })}
      </div>

      {drag && drag.moved && (
        <div className="drag-coords-pill">
          X: {Math.round(drag.currentBbox[0])}pt, Y: {Math.round(drag.currentBbox[1])}pt •{" "}
          {Math.round(drag.currentBbox[2] - drag.currentBbox[0])}×
          {Math.round(drag.currentBbox[3] - drag.currentBbox[1])}pt
        </div>
      )}
    </div>
  );
};
