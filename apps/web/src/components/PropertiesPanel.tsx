import React, { useEffect, useState } from "react";
import type { AnyPageElement } from "../types/ir";
import type { DraftTextPreview } from "../utils/geometry";

interface PropertiesPanelProps {
  selected: AnyPageElement | null;
  selectionScope: "box" | "content";
  onChangeSelectionScope: (scope: "box" | "content") => void;
  onDraftTextChange?: (preview: DraftTextPreview | null) => void;
  busy: boolean;
  moveResizeMode: boolean;
  clipboardLabel?: string | null;
  onRunOcr?: () => void;
  onToggleMoveResizeMode: () => void;
  onCopySelected?: (element: AnyPageElement, scope?: "box" | "content") => void;
  onStartPasteMode?: () => void;
  onPasteNow?: () => void;
  onApplyTextEdit: (payload: {
    elementId: string;
    text: string;
    fontSize?: number;
    fillColor?: string;
    fontWeight?: "normal" | "bold";
    italic?: boolean;
    alignment?: "left" | "center" | "right";
  }) => void;
  onMoveResizeText: (elementId: string, bbox: [number, number, number, number], scope?: "box" | "content") => void;
  onDeleteText: (elementId: string) => void;
  onTableAction: (
    tableId: string,
    op:
      | "edit_table_cell"
      | "insert_table_row"
      | "delete_table_row"
      | "insert_table_column"
      | "delete_table_column"
      | "move_table"
      | "resize_table",
    extra?: { row_index?: number; col_index?: number; text?: string; bbox?: [number, number, number, number] },
  ) => void;
  onImageMoveResize: (
    imageId: string,
    bbox: [number, number, number, number],
    preserveAspect: boolean,
    cropNorm?: [number, number, number, number],
  ) => void;
  onReplaceImage: (imageId: string, file: File) => void;
  onDeleteImage: (imageId: string) => void;
}

const EDITABILITY_LABELS: Record<string, string> = {
  native_editable: "Native Editable",
  reconstructed_editable: "Reconstructed Editable",
  ocr_editable: "OCR Editable",
  limited: "Limited (Read-Only)",
  unsupported: "Unsupported",
};

export const PropertiesPanel: React.FC<PropertiesPanelProps> = ({
  selected,
  selectionScope,
  onChangeSelectionScope,
  onDraftTextChange,
  busy,
  moveResizeMode,
  clipboardLabel,
  onRunOcr,
  onToggleMoveResizeMode,
  onCopySelected,
  onStartPasteMode,
  onPasteNow,
  onApplyTextEdit,
  onMoveResizeText,
  onDeleteText,
  onTableAction,
  onImageMoveResize,
  onReplaceImage,
  onDeleteImage,
}) => {
  const [draftText, setDraftText] = useState("");
  const [fontSize, setFontSize] = useState(12);
  const [fillColor, setFillColor] = useState("#000000");
  const [fontWeight, setFontWeight] = useState<"normal" | "bold">("normal");
  const [italic, setItalic] = useState(false);
  const [alignment, setAlignment] = useState<"left" | "center" | "right">("left");
  const [boxX, setBoxX] = useState(0);
  const [boxY, setBoxY] = useState(0);
  const [boxW, setBoxW] = useState(100);
  const [boxH, setBoxH] = useState(24);

  // Table cell state
  const [activeCell, setActiveCell] = useState<{ row: number; col: number }>({ row: 0, col: 0 });
  const [cellDraft, setCellDraft] = useState("");

  // Image state
  const [keepAspect, setKeepAspect] = useState(true);
  const [cropRight, setCropRight] = useState(1);

  useEffect(() => {
    if (!selected) {
      onDraftTextChange?.(null);
      return;
    }
    const activeBox =
      selected.type === "text_block" && selected.container && selectionScope === "box"
        ? selected.container.bbox
        : selected.bbox;
    setBoxX(Math.round(activeBox[0]));
    setBoxY(Math.round(activeBox[1]));
    setBoxW(Math.round(activeBox[2] - activeBox[0]));
    setBoxH(Math.round(activeBox[3] - activeBox[1]));
  }, [selected, selectionScope, onDraftTextChange]);

  useEffect(() => {
    if (!selected) return;
    if (selected.type === "text_block") {
      setDraftText(selected.content);
      setFontSize(selected.style.extracted.font_size ?? 12);
      setFillColor(selected.style.extracted.fill_color ?? "#000000");
      setFontWeight(selected.style.extracted.font_weight === "bold" ? "bold" : "normal");
      setItalic(Boolean(selected.style.extracted.italic));
      const a = selected.style.inferred.alignment;
      setAlignment(a === "center" || a === "right" ? a : "left");
      onDraftTextChange?.(null);
    } else if (selected.type === "table") {
      setActiveCell({ row: 0, col: 0 });
      const first = selected.cells.find((c) => c.row_index === 0 && c.col_index === 0);
      setCellDraft(first?.text ?? "");
    } else if (selected.type === "image") {
      setKeepAspect(selected.preserve_aspect_ratio ?? true);
      setCropRight(selected.crop_norm ? selected.crop_norm[2] : 1);
    }
  }, [selected, onDraftTextChange]);

  if (!selected) {
    return (
      <aside className="inspector-panel">
        <h3>Inspector</h3>
        <p className="muted">
          Click any highlighted region on the page to inspect extracted properties or edit text, tables, and images.
        </p>
        <div className="legend">
          <div><span className="dot native" /> Native Editable</div>
          <div><span className="dot reconstructed" /> Reconstructed Editable</div>
          <div><span className="dot ocr" /> OCR Text (Verify Confidence)</div>
          <div><span className="dot table" /> Table</div>
          <div><span className="dot limited" /> Image / Link</div>
        </div>
        {clipboardLabel && (
          <div className="clipboard-card">
            <div className="clipboard-card-title">Clipboard Ready</div>
            <div className="clipboard-card-label">{clipboardLabel}</div>
            <div className="action-row" style={{ marginTop: 8 }}>
              {onStartPasteMode && (
                <button type="button" className="btn-primary" disabled={busy} onClick={onStartPasteMode}>
                  Click Page to Paste
                </button>
              )}
              {onPasteNow && (
                <button type="button" disabled={busy} onClick={onPasteNow}>
                  Paste Here
                </button>
              )}
            </div>
          </div>
        )}
        {onRunOcr && (
          <div style={{ marginTop: 18 }}>
            <button type="button" style={{ width: "100%" }} disabled={busy} onClick={onRunOcr}>
              Run OCR on Page
            </button>
          </div>
        )}
      </aside>
    );
  }

  if (selected.type === "link") {
    return (
      <aside className="inspector-panel">
        <div className="panel-header">
          <h3>Hyperlink</h3>
          <span className="badge limited">Preserved</span>
        </div>
        <dl className="prop-list">
          <dt>Target URI</dt>
          <dd>{selected.uri ?? "Internal page destination"}</dd>
        </dl>
        <p className="warning-box">Unaffected links and bookmarks are preserved automatically on export.</p>
      </aside>
    );
  }

  if (selected.type === "table") {
    return (
      <aside className="inspector-panel">
        <div className="panel-header">
          <h3>Table ({selected.row_count}×{selected.col_count})</h3>
          <span className={`badge ${selected.editability}`}>
            {EDITABILITY_LABELS[selected.editability] ?? selected.editability}
          </span>
        </div>

        <div className="table-grid-preview">
          {Array.from({ length: selected.row_count }, (_, ri) => (
            <div key={ri} className="table-grid-row">
              {Array.from({ length: selected.col_count }, (_, ci) => {
                const cell = selected.cells.find((c) => c.row_index === ri && c.col_index === ci);
                const isActive = activeCell.row === ri && activeCell.col === ci;
                return (
                  <button
                    key={ci}
                    type="button"
                    className={`cell-btn ${isActive ? "active" : ""}`}
                    onClick={() => {
                      setActiveCell({ row: ri, col: ci });
                      setCellDraft(cell?.text ?? "");
                    }}
                  >
                    {cell?.text || "—"}
                  </button>
                );
              })}
            </div>
          ))}
        </div>

        <label className="field-label" htmlFor="table-cell-input">
          Cell (Row {activeCell.row + 1}, Col {activeCell.col + 1})
        </label>
        <input
          id="table-cell-input"
          type="text"
          value={cellDraft}
          onChange={(e) => setCellDraft(e.target.value)}
          disabled={busy}
        />
        <div className="action-row">
          <button
            type="button"
            className="btn-primary"
            disabled={busy}
            onClick={() =>
              onTableAction(selected.id, "edit_table_cell", {
                row_index: activeCell.row,
                col_index: activeCell.col,
                text: cellDraft,
              })
            }
          >
            Save Cell
          </button>
        </div>

        <div className="toggle-row">
          <button
            type="button"
            disabled={busy}
            onClick={() => onTableAction(selected.id, "insert_table_row", { row_index: activeCell.row + 1 })}
          >
            + Row
          </button>
          <button
            type="button"
            disabled={busy || selected.row_count <= 1}
            onClick={() => onTableAction(selected.id, "delete_table_row", { row_index: activeCell.row })}
          >
            - Row
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => onTableAction(selected.id, "insert_table_column", { col_index: activeCell.col + 1 })}
          >
            + Col
          </button>
          <button
            type="button"
            disabled={busy || selected.col_count <= 1}
            onClick={() => onTableAction(selected.id, "delete_table_column", { col_index: activeCell.col })}
          >
            - Col
          </button>
        </div>

        <div className="panel-header" style={{ marginTop: 14 }}>
          <h4 style={{ margin: 0 }}>Position & Box</h4>
          <div className="mini-actions">
            {onCopySelected && (
              <button type="button" disabled={busy} onClick={() => onCopySelected(selected)}>
                Copy
              </button>
            )}
            <button
              type="button"
              className={moveResizeMode ? "active" : ""}
              onClick={onToggleMoveResizeMode}
            >
              {moveResizeMode ? "Drag Mode On" : "Move/Resize"}
            </button>
          </div>
        </div>
        <div className="style-grid">
          <div>
            <label className="field-label" htmlFor="tbl-x">X (pt)</label>
            <input id="tbl-x" type="number" value={boxX} onChange={(e) => setBoxX(Number(e.target.value))} />
          </div>
          <div>
            <label className="field-label" htmlFor="tbl-y">Y (pt)</label>
            <input id="tbl-y" type="number" value={boxY} onChange={(e) => setBoxY(Number(e.target.value))} />
          </div>
          <div>
            <label className="field-label" htmlFor="tbl-w">Width (pt)</label>
            <input id="tbl-w" type="number" min={60} value={boxW} onChange={(e) => setBoxW(Number(e.target.value))} />
          </div>
          <div style={{ display: "flex", alignItems: "flex-end" }}>
            <button
              type="button"
              style={{ width: "100%" }}
              disabled={busy}
              onClick={() => onTableAction(selected.id, "resize_table", { bbox: [boxX, boxY, boxX + boxW, boxY + boxH] })}
            >
              Apply Box
            </button>
          </div>
        </div>

        {selected.warnings.length > 0 && (
          <div className="warning-box">
            {selected.warnings.map((w, i) => <div key={i}>• {w}</div>)}
          </div>
        )}
      </aside>
    );
  }

  if (selected.type === "image") {
    return (
      <aside className="inspector-panel">
        <div className="panel-header">
          <h3>Image Element</h3>
          <span className={`badge ${selected.editability}`}>
            {EDITABILITY_LABELS[selected.editability] ?? selected.editability}
          </span>
        </div>

        <dl className="prop-list">
          <dt>Source Pixels</dt>
          <dd>{selected.width_px ?? "?"} × {selected.height_px ?? "?"} px</dd>
        </dl>

        <div className="style-grid">
          <div>
            <label className="field-label" htmlFor="img-x">X (pt)</label>
            <input id="img-x" type="number" value={boxX} onChange={(e) => setBoxX(Number(e.target.value))} />
          </div>
          <div>
            <label className="field-label" htmlFor="img-y">Y (pt)</label>
            <input id="img-y" type="number" value={boxY} onChange={(e) => setBoxY(Number(e.target.value))} />
          </div>
          <div>
            <label className="field-label" htmlFor="img-w">Width (pt)</label>
            <input id="img-w" type="number" min={16} value={boxW} onChange={(e) => setBoxW(Number(e.target.value))} />
          </div>
          <div>
            <label className="field-label" htmlFor="img-h">Height (pt)</label>
            <input id="img-h" type="number" min={16} value={boxH} onChange={(e) => setBoxH(Number(e.target.value))} />
          </div>
        </div>

        <label className="check-row">
          <input type="checkbox" checked={keepAspect} onChange={(e) => setKeepAspect(e.target.checked)} />
          Preserve aspect ratio
        </label>

        <label className="field-label" htmlFor="img-crop">Horizontal Crop End (0.2–1.0)</label>
        <input
          id="img-crop"
          type="number"
          min={0.2}
          max={1}
          step={0.1}
          value={cropRight}
          onChange={(e) => setCropRight(Number(e.target.value))}
        />

        <div className="action-row">
          <button
            type="button"
            className={moveResizeMode ? "active" : ""}
            style={{ flex: 1 }}
            onClick={onToggleMoveResizeMode}
          >
            {moveResizeMode ? "Drag Mode On" : "Move/Resize"}
          </button>
          {onCopySelected && (
            <button type="button" disabled={busy} onClick={() => onCopySelected(selected)}>
              Copy Image
            </button>
          )}
        </div>

        <div className="action-row">
          <button
            type="button"
            className="btn-primary"
            disabled={busy}
            onClick={() =>
              onImageMoveResize(
                selected.id,
                [boxX, boxY, boxX + boxW, boxY + boxH],
                keepAspect,
                cropRight < 1 ? [0, 0, cropRight, 1] : undefined,
              )
            }
          >
            Update Image
          </button>
          <button
            type="button"
            className="btn-danger"
            disabled={busy}
            onClick={() => onDeleteImage(selected.id)}
          >
            Delete
          </button>
        </div>

        <div className="action-row">
          <label className="upload-btn" style={{ width: "100%", textAlign: "center" }}>
            Replace Image (PNG/JPG)
            <input
              type="file"
              accept="image/png,image/jpeg"
              hidden
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) onReplaceImage(selected.id, f);
              }}
            />
          </label>
        </div>

        {selected.warnings && selected.warnings.length > 0 && (
          <div className="warning-box">
            {selected.warnings.map((w, i) => <div key={i}>• {w}</div>)}
          </div>
        )}
      </aside>
    );
  }

  return (
    <aside className="inspector-panel">
      <div className="panel-header">
        <h3>{selected.container ? "Shaded / Bordered Box" : "Text Block"}</h3>
        <span className={`badge ${selected.editability}`}>
          {EDITABILITY_LABELS[selected.editability] ?? selected.editability}
        </span>
      </div>

      {selected.container && (
        <>
          <div className="container-chip">
            <span
              className="container-swatch"
              style={{
                backgroundColor: selected.container.fill_color ?? "#ffffff",
                borderColor: selected.container.stroke_color ?? "#cbd5e1",
              }}
            />
            <span>
              {selected.container.fill_color ? `Fill ${selected.container.fill_color}` : "No fill"}
              {selected.container.stroke_color ? ` • Border ${selected.container.stroke_color}` : ""}
            </span>
          </div>
          <div className="scope-switcher" role="group" aria-label="Selection scope">
            <button
              type="button"
              className={selectionScope === "box" ? "active" : ""}
              onClick={() => onChangeSelectionScope("box")}
            >
              Complete Box
            </button>
            <button
              type="button"
              className={selectionScope === "content" ? "active" : ""}
              onClick={() => onChangeSelectionScope("content")}
            >
              Content Only
            </button>
          </div>
          <p className="muted" style={{ fontSize: 11, margin: "-4px 0 8px" }}>
            Click shaded area for Complete Box, or click text for Content Only. Shade &amp; border auto-grow with text.
          </p>
        </>
      )}

      <label className="field-label" htmlFor="text-editor-input">
        Text Content ({selected.role})
      </label>
      <textarea
        id="text-editor-input"
        rows={5}
        value={draftText}
        onChange={(e) => {
          const nextText = e.target.value;
          setDraftText(nextText);
          onDraftTextChange?.({ elementId: selected.id, text: nextText, fontSize, fontWeight });
        }}
        disabled={busy}
      />

      <div className="style-grid">
        <div>
          <label className="field-label" htmlFor="font-size-input">Size (pt)</label>
          <input
            id="font-size-input"
            type="number"
            min={6}
            max={144}
            step={0.5}
            value={fontSize}
            onChange={(e) => {
              const nextFs = Number(e.target.value);
              setFontSize(nextFs);
              onDraftTextChange?.({ elementId: selected.id, text: draftText, fontSize: nextFs, fontWeight });
            }}
            disabled={busy}
          />
        </div>
        <div>
          <label className="field-label" htmlFor="fill-color-input">Color</label>
          <input
            id="fill-color-input"
            type="color"
            value={fillColor}
            onChange={(e) => setFillColor(e.target.value)}
            disabled={busy}
          />
        </div>
      </div>

      <div className="toggle-row">
        <button
          type="button"
          className={`toggle-btn ${fontWeight === "bold" ? "active" : ""}`}
          onClick={() => {
            const nextW = fontWeight === "bold" ? "normal" : "bold";
            setFontWeight(nextW);
            onDraftTextChange?.({ elementId: selected.id, text: draftText, fontSize, fontWeight: nextW });
          }}
          disabled={busy}
        >
          <strong>B</strong>
        </button>
        <button
          type="button"
          className={`toggle-btn ${italic ? "active" : ""}`}
          onClick={() => setItalic(!italic)}
          disabled={busy}
        >
          <em>I</em>
        </button>
        {(["left", "center", "right"] as const).map((al) => (
          <button
            key={al}
            type="button"
            className={`toggle-btn ${alignment === al ? "active" : ""}`}
            onClick={() => setAlignment(al)}
            disabled={busy}
          >
            {al[0].toUpperCase()}
          </button>
        ))}
      </div>

      <div className="action-row">
        <button
          type="button"
          className="btn-primary"
          disabled={busy}
          onClick={() => {
            const origSize = selected.style.extracted.font_size ?? 12;
            const origColor = selected.style.extracted.fill_color ?? "#000000";
            const origWeight = selected.style.extracted.font_weight === "bold" ? "bold" : "normal";
            const origItalic = Boolean(selected.style.extracted.italic);
            const origAlign =
              selected.style.inferred.alignment === "center" || selected.style.inferred.alignment === "right"
                ? selected.style.inferred.alignment
                : "left";
            onApplyTextEdit({
              elementId: selected.id,
              text: draftText,
              ...(fontSize !== origSize ? { fontSize } : {}),
              ...(fillColor !== origColor ? { fillColor } : {}),
              ...(fontWeight !== origWeight ? { fontWeight } : {}),
              ...(italic !== origItalic ? { italic } : {}),
              ...(alignment !== origAlign ? { alignment } : {}),
            });
          }}
        >
          {busy ? "Applying..." : "Apply Edit"}
        </button>
        <button
          type="button"
          className="btn-danger"
          disabled={busy}
          onClick={() => onDeleteText(selected.id)}
        >
          Delete
        </button>
        {onCopySelected && (
          <button
            type="button"
            disabled={busy}
            onClick={() => onCopySelected(selected, selected.container ? selectionScope : "box")}
          >
            {selected.container
              ? selectionScope === "box"
                ? "Copy Box"
                : "Copy Content"
              : "Copy"}
          </button>
        )}
      </div>
      {selected.container && onCopySelected && (
        <div className="action-row" style={{ marginTop: 6 }}>
          <button
            type="button"
            style={{ flex: 1 }}
            disabled={busy}
            onClick={() => onCopySelected(selected, "box")}
          >
            Copy Complete Box
          </button>
          <button
            type="button"
            style={{ flex: 1 }}
            disabled={busy}
            onClick={() => onCopySelected(selected, "content")}
          >
            Copy Content Only
          </button>
        </div>
      )}

      <div className="panel-header" style={{ marginTop: 14 }}>
        <h4 style={{ margin: 0 }}>
          {selected.container && selectionScope === "box" ? "Box Position & Size" : "Content Position & Size"}
        </h4>
        <button
          type="button"
          className={moveResizeMode ? "active" : ""}
          onClick={onToggleMoveResizeMode}
        >
          {moveResizeMode ? "Drag Mode On" : "Move/Resize"}
        </button>
      </div>
      {moveResizeMode && (
        <p className="muted" style={{ fontSize: 11.5, margin: "4px 0 6px" }}>
          Drag any text or image on the PDF page, or pull corner/edge handles to resize.
        </p>
      )}
      <div className="style-grid">
        <div>
          <label className="field-label" htmlFor="tb-x">X (pt)</label>
          <input id="tb-x" type="number" value={boxX} onChange={(e) => setBoxX(Number(e.target.value))} />
        </div>
        <div>
          <label className="field-label" htmlFor="tb-y">Y (pt)</label>
          <input id="tb-y" type="number" value={boxY} onChange={(e) => setBoxY(Number(e.target.value))} />
        </div>
        <div>
          <label className="field-label" htmlFor="tb-w">Width (pt)</label>
          <input id="tb-w" type="number" min={24} value={boxW} onChange={(e) => setBoxW(Number(e.target.value))} />
        </div>
        <div>
          <label className="field-label" htmlFor="tb-h">Height (pt)</label>
          <input id="tb-h" type="number" min={12} value={boxH} onChange={(e) => setBoxH(Number(e.target.value))} />
        </div>
      </div>
      <div className="action-row">
        <button
          type="button"
          style={{ width: "100%" }}
          disabled={busy}
          onClick={() =>
            onMoveResizeText(
              selected.id,
              [boxX, boxY, boxX + boxW, boxY + boxH],
              selected.container ? selectionScope : "box",
            )
          }
        >
          {selected.container && selectionScope === "box" ? "Apply Complete Box" : "Apply Content Box"}
        </button>
      </div>

      <h4>Extracted PDF Metadata</h4>
      <dl className="prop-list">
        <dt>Source Type / Policy</dt>
        <dd>{selected.source_type} / {selected.layout_policy}</dd>
        <dt>Font Name</dt>
        <dd>{selected.style.extracted.font_name ?? "unknown"}</dd>
        <dt>Confidence (Text / Font)</dt>
        <dd>
          {(selected.confidence.text * 100).toFixed(0)}% /{" "}
          {(selected.confidence.font * 100).toFixed(0)}%
        </dd>
      </dl>

      {selected.warnings.length > 0 && (
        <div className="warning-box">
          {selected.warnings.map((w, i) => <div key={i}>• {w}</div>)}
        </div>
      )}
    </aside>
  );
};
