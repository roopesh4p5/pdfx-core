import React, { useCallback, useEffect, useRef, useState } from "react";
import { PdfPageCanvas } from "./components/PdfPageCanvas";
import { PropertiesPanel } from "./components/PropertiesPanel";
import {
  ApiError,
  applyEdit,
  copyElement,
  deleteDocument,
  exportDocument,
  getClipboard,
  getDocument,
  getPageIR,
  listDocuments,
  pasteElement,
  redoEdit,
  rollbackVersion,
  runOcr,
  thumbnailUrl,
  undoEdit,
  unlockDocument,
  uploadDocument,
  uploadImageAsset,
  workingPdfUrl,
  type ClipboardSummary,
} from "./services/api";
import type { AnyPageElement, DocumentDetail, DocumentListItem, PageIR } from "./types/ir";
import type { DraftTextPreview } from "./utils/geometry";

const DOC_IDS_STORAGE_KEY = "pdfx_doc_ids";
const CLIPBOARD_STORAGE_KEY = "pdfx_has_clipboard";

function readLocalDocIds(): string[] {
  try {
    const raw = window.localStorage.getItem(DOC_IDS_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === "string" && x.length > 0) : [];
  } catch {
    return [];
  }
}

function writeLocalDocIds(ids: string[]): void {
  try {
    const unique = Array.from(new Set(ids));
    window.localStorage.setItem(DOC_IDS_STORAGE_KEY, JSON.stringify(unique));
  } catch {
    // Ignore storage quota/private-mode errors
  }
}

function addLocalDocId(docId: string): void {
  writeLocalDocIds([docId, ...readLocalDocIds()]);
}

function removeLocalDocId(docId: string): void {
  writeLocalDocIds(readLocalDocIds().filter((id) => id !== docId));
}

export const App: React.FC = () => {
  const [docs, setDocs] = useState<DocumentListItem[]>([]);
  const [activeDoc, setActiveDoc] = useState<DocumentDetail | null>(null);
  const [pageIndex, setPageIndex] = useState(0);
  const [pageIr, setPageIr] = useState<PageIR | null>(null);
  const [selected, setSelected] = useState<AnyPageElement | null>(null);
  const [selectionScope, setSelectionScope] = useState<"box" | "content">("box");
  const [draftTextPreview, setDraftTextPreview] = useState<DraftTextPreview | null>(null);
  const [scale, setScale] = useState(1.0);
  const hasAutoFitRef = useRef(false);
  const lastDocIdRef = useRef<string | null>(null);
  const [insertMode, setInsertMode] = useState<"none" | "text" | "table" | "paste">("none");
  const [clipboard, setClipboard] = useState<ClipboardSummary | null>(null);
  const [moveResizeMode, setMoveResizeMode] = useState(false);
  const [expandedDocs, setExpandedDocs] = useState<Record<string, boolean>>({});
  const [showOverlays, setShowOverlays] = useState(true);
  const [showHistory, setShowHistory] = useState(false);
  const [unlockPw, setUnlockPw] = useState("");
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<{ id: number; kind: "error" | "info" | "success"; text: string } | null>(null);
  const [lastExportUrl, setLastExportUrl] = useState<string | null>(null);

  const notify = useCallback((kind: "error" | "info" | "success", text: string) => {
    setToast({ id: Date.now(), kind, text });
  }, []);

  useEffect(() => {
    if (!toast) return;
    const ms = toast.kind === "error" ? 6000 : 3200;
    const t = window.setTimeout(() => setToast(null), ms);
    return () => window.clearTimeout(t);
  }, [toast]);

  const refreshDocList = useCallback(async () => {
    try {
      const localIds = readLocalDocIds();
      if (localIds.length === 0) {
        setDocs([]);
        return;
      }
      const list = await listDocuments(localIds);
      const existingIds = new Set(list.map((d) => d.id));
      writeLocalDocIds(localIds.filter((id) => existingIds.has(id)));
      setDocs(list);
    } catch (err) {
      notify("error", err instanceof Error ? err.message : "Failed to load documents");
    }
  }, [notify]);

  useEffect(() => {
    refreshDocList();
    try {
      if (window.localStorage.getItem(CLIPBOARD_STORAGE_KEY)) {
        getClipboard()
          .then((c) => setClipboard(c))
          .catch(() => {});
      }
    } catch {
      // Ignore storage errors
    }
  }, [refreshDocList]);

  const fitToWidth = useCallback((ir: PageIR | null) => {
    if (!ir) return;
    const avail = Math.max(320, window.innerWidth - 540);
    const fit = Math.min(1.5, Math.max(0.5, avail / ir.geometry.visual_width));
    setScale(Number(fit.toFixed(2)));
  }, []);

  const loadDocAndPage = useCallback(
    async (docId: string, pIdx: number, keepSelectedId?: string | null) => {
      const isDocSwitch = lastDocIdRef.current !== docId;
      if (isDocSwitch) setBusy(true);
      try {
        const detail = await getDocument(docId);
        setActiveDoc(detail);
        if (detail.locked) {
          setPageIr(null);
          setSelected(null);
          return;
        }
        const safeIdx = Math.max(0, Math.min(pIdx, Math.max(0, detail.page_count - 1)));
        const pageResp = await getPageIR(docId, safeIdx);
        setPageIr(pageResp.page);
        setPageIndex(safeIdx);
        if (keepSelectedId) {
          const allEls: AnyPageElement[] = [
            ...pageResp.page.text_blocks,
            ...pageResp.page.tables,
            ...pageResp.page.images,
            ...pageResp.page.links,
          ];
          setSelected(allEls.find((el) => el.id === keepSelectedId) ?? null);
        } else {
          setSelected(null);
        }
        setExpandedDocs((prev) => ({ ...prev, [docId]: true }));
        if (isDocSwitch) {
          lastDocIdRef.current = docId;
          hasAutoFitRef.current = false;
        }
        if (!hasAutoFitRef.current) {
          fitToWidth(pageResp.page);
          hasAutoFitRef.current = true;
        }
      } catch (err) {
        notify("error", err instanceof Error ? err.message : "Failed to open document");
      } finally {
        if (isDocSwitch) setBusy(false);
      }
    },
    [fitToWidth, notify],
  );

  const handleCopyElement = useCallback(
    async (el: AnyPageElement | null, explicitScope?: "box" | "content") => {
      if (!activeDoc || !el || el.type === "link") return;
      const scope =
        explicitScope ?? (el.type === "text_block" && el.container ? selectionScope : "box");
      try {
        const res = await copyElement(activeDoc.id, pageIndex, el.id, scope);
        setClipboard(res);
        try {
          if (res.has_item) window.localStorage.setItem(CLIPBOARD_STORAGE_KEY, "1");
        } catch {
          // Ignore storage errors
        }
        notify("success", `Copied ${res.item?.label ?? "item"} — go to any page/doc and click Paste or Cmd+V`);
      } catch (err) {
        notify("error", err instanceof Error ? err.message : "Copy failed");
      }
    },
    [activeDoc, pageIndex, selectionScope, notify],
  );

  const handlePasteElement = useCallback(
    async (irX?: number, irY?: number) => {
      if (!activeDoc || activeDoc.locked || !clipboard?.has_item) return;
      setInsertMode("none");
      setBusy(true);
      setLastExportUrl(null);
      try {
        const res = await pasteElement(activeDoc.id, {
          operation_id: crypto.randomUUID(),
          base_document_version: activeDoc.current_version,
          page_index: pageIndex,
          ...(irX !== undefined && irY !== undefined ? { x: irX, y: irY } : {}),
        });
        await Promise.all([
          refreshDocList(),
          loadDocAndPage(activeDoc.id, pageIndex, res.element_id ?? null),
        ]);
        notify("success", `Pasted item onto Page ${pageIndex + 1} (v${res.document_version})`);
      } catch (err) {
        notify("error", err instanceof Error ? err.message : "Paste failed");
      } finally {
        setBusy(false);
      }
    },
    [activeDoc, clipboard, pageIndex, refreshDocList, loadDocAndPage, notify],
  );

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      if (e.key === "Escape") {
        setSelected(null);
        setInsertMode("none");
        setMoveResizeMode(false);
        setShowHistory(false);
      } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "c") {
        if (window.getSelection()?.toString()) return;
        if (selected && selected.type !== "link") {
          e.preventDefault();
          handleCopyElement(selected);
        }
      } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "v") {
        if (activeDoc && !activeDoc.locked && clipboard?.has_item) {
          e.preventDefault();
          handlePasteElement();
        }
      } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z" && activeDoc && !activeDoc.locked) {
        e.preventDefault();
        if (e.shiftKey && activeDoc.can_redo) {
          redoEdit(activeDoc.id).then(() => loadDocAndPage(activeDoc.id, pageIndex));
        } else if (!e.shiftKey && activeDoc.can_undo) {
          undoEdit(activeDoc.id).then(() => loadDocAndPage(activeDoc.id, pageIndex));
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [activeDoc, pageIndex, selected, clipboard, loadDocAndPage, handleCopyElement, handlePasteElement]);

  const handleUpload = async (file: File | undefined) => {
    if (!file) return;
    setBusy(true);
    notify("info", `Uploading and analyzing ${file.name}...`);
    setLastExportUrl(null);
    try {
      const created = await uploadDocument(file);
      addLocalDocId(created.id);
      await refreshDocList();
      await loadDocAndPage(created.id, 0);
      notify(
        created.locked ? "info" : "success",
        created.locked ? `${file.name} is password-protected.` : `Loaded ${file.name}`,
      );
    } catch (err) {
      notify("error", err instanceof Error ? err.message : "Upload failed");
    } finally {
      setBusy(false);
    }
  };

  const handleUnlock = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeDoc || !unlockPw) return;
    setBusy(true);
    try {
      await unlockDocument(activeDoc.id, unlockPw);
      setUnlockPw("");
      await refreshDocList();
      await loadDocAndPage(activeDoc.id, 0);
      notify("success", "Document unlocked and analyzed.");
    } catch (err) {
      notify("error", err instanceof Error ? err.message : "Unlock failed");
    } finally {
      setBusy(false);
    }
  };

  const runEdit = async (
    operationType: string,
    payload: Record<string, unknown>,
    targetElementId?: string,
    options?: Record<string, unknown>,
  ) => {
    if (!activeDoc) return;
    setBusy(true);
    setLastExportUrl(null);
    try {
      const res = await applyEdit(activeDoc.id, {
        operation_id: crypto.randomUUID(),
        base_document_version: activeDoc.current_version,
        page_index: pageIndex,
        target_element_id: targetElementId,
        operation_type: operationType,
        payload,
        options,
      });
      await Promise.all([
        refreshDocList(),
        loadDocAndPage(activeDoc.id, pageIndex, res.element_id ?? targetElementId),
      ]);
      notify(
        res.warnings.length > 0 ? "info" : "success",
        res.warnings.length > 0
          ? `${res.layout_strategy}: ${res.warnings[0]}`
          : `Saved edit (v${res.document_version})`,
      );
    } catch (err) {
      if (err instanceof ApiError && err.details?.requires_confirmation && operationType === "delete_page") {
        if (window.confirm(`${err.message} Proceed with deleting page ${pageIndex + 1}?`)) {
          await runEdit("delete_page", {}, undefined, { force: true });
          return;
        }
      }
      notify("error", err instanceof Error ? err.message : "Edit failed");
    } finally {
      setBusy(false);
    }
  };

  const handleInsertAtPoint = async (kind: "text" | "table" | "paste", irX: number, irY: number) => {
    setInsertMode("none");
    if (kind === "paste") {
      await handlePasteElement(irX, irY);
      return;
    }
    if (kind === "text") {
      await runEdit("insert_text", {
        text: "New text block",
        font_size: 12,
        fill_color: "#000000",
        bbox: [irX, irY, irX + 220, irY + 24],
      });
    } else {
      await runEdit("insert_table", {
        bbox: [irX, irY, irX + 320, irY + 72],
      });
    }
  };

  const handleInsertImageFile = async (file: File | undefined) => {
    if (!activeDoc || !file) return;
    setBusy(true);
    try {
      const { asset_name } = await uploadImageAsset(activeDoc.id, file);
      await runEdit("insert_image", { asset_name, preserve_aspect_ratio: true });
    } catch (err) {
      notify("error", err instanceof Error ? err.message : "Image upload failed");
      setBusy(false);
    }
  };

  const handleReplaceImage = async (imageId: string, file: File) => {
    if (!activeDoc) return;
    setBusy(true);
    try {
      const { asset_name } = await uploadImageAsset(activeDoc.id, file);
      await runEdit("replace_image", { asset_name, preserve_aspect_ratio: true }, imageId);
    } catch (err) {
      notify("error", err instanceof Error ? err.message : "Image replace failed");
      setBusy(false);
    }
  };

  const handleRunOcr = async () => {
    if (!activeDoc) return;
    setBusy(true);
    notify("info", `Running OCR on Page ${pageIndex + 1}...`);
    try {
      const res = await runOcr(activeDoc.id, pageIndex);
      await loadDocAndPage(activeDoc.id, pageIndex);
      notify("success", `OCR recognized ${res.recognized_blocks} region(s) on Page ${pageIndex + 1}.`);
    } catch (err) {
      notify("error", err instanceof Error ? err.message : "OCR failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="top-left">
          <div className="brand">
            <strong>PDFX</strong>
          </div>
          {activeDoc && <span className="doc-title-chip" title={activeDoc.file_name}>{activeDoc.file_name}</span>}
        </div>

        {activeDoc && !activeDoc.locked && (
          <div className="top-center tool-group">
            <button
              type="button"
              className={showOverlays ? "active" : ""}
              title="Toggle editable region overlays"
              onClick={() => setShowOverlays(!showOverlays)}
            >
              {showOverlays ? "Overlays On" : "Overlays Off"}
            </button>
            <button
              type="button"
              className={moveResizeMode ? "active" : ""}
              title="Drag and resize elements directly on the page"
              onClick={() => {
                setInsertMode("none");
                setMoveResizeMode((v) => !v);
              }}
            >
              {moveResizeMode ? "Move/Resize On" : "Move/Resize"}
            </button>
            <button
              type="button"
              className={insertMode === "text" ? "active" : ""}
              onClick={() => {
                setMoveResizeMode(false);
                setInsertMode(insertMode === "text" ? "none" : "text");
              }}
            >
              {insertMode === "text" ? "Click Page..." : "+ Text"}
            </button>
            <button
              type="button"
              className={insertMode === "table" ? "active" : ""}
              onClick={() => {
                setMoveResizeMode(false);
                setInsertMode(insertMode === "table" ? "none" : "table");
              }}
            >
              {insertMode === "table" ? "Click Page..." : "+ Table"}
            </button>
            <label className="upload-btn">
              + Image
              <input type="file" accept="image/png,image/jpeg" hidden onChange={(e) => handleInsertImageFile(e.target.files?.[0])} />
            </label>
            <button
              type="button"
              disabled={busy || !selected || selected.type === "link"}
              title="Copy selected item (Cmd/Ctrl+C)"
              onClick={() => handleCopyElement(selected)}
            >
              {selected?.type === "text_block" && selected.container
                ? selectionScope === "box"
                  ? "Copy Box"
                  : "Copy Content"
                : "Copy"}
            </button>
            <button
              type="button"
              className={insertMode === "paste" ? "active" : ""}
              disabled={busy || !clipboard?.has_item}
              title={clipboard?.item ? `Paste ${clipboard.item.label} anywhere on any page/doc (or Cmd/Ctrl+V)` : "Copy an item first"}
              onClick={() => {
                setMoveResizeMode(false);
                setInsertMode(insertMode === "paste" ? "none" : "paste");
              }}
            >
              {insertMode === "paste" ? "Click Page..." : "Paste"}
            </button>
            <button
              type="button"
              disabled={busy || !activeDoc.can_undo}
              title="Undo (Cmd/Ctrl+Z)"
              onClick={async () => {
                await undoEdit(activeDoc.id);
                await loadDocAndPage(activeDoc.id, pageIndex);
              }}
            >
              Undo
            </button>
            <button
              type="button"
              disabled={busy || !activeDoc.can_redo}
              title="Redo (Cmd/Ctrl+Shift+Z)"
              onClick={async () => {
                await redoEdit(activeDoc.id);
                await loadDocAndPage(activeDoc.id, pageIndex);
              }}
            >
              Redo
            </button>
          </div>
        )}

        <div className="top-right">
          {activeDoc && !activeDoc.locked && (
            <button
              type="button"
              className={showHistory ? "active" : ""}
              onClick={() => setShowHistory(!showHistory)}
            >
              History ({activeDoc.operations.length})
            </button>
          )}
          <label className="upload-btn">
            + Open PDF
            <input type="file" accept="application/pdf,.pdf" hidden onChange={(e) => handleUpload(e.target.files?.[0])} />
          </label>
          {activeDoc && !activeDoc.locked && (
            <>
              <button
                type="button"
                className="btn-primary"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    const exp = await exportDocument(activeDoc.id);
                    setLastExportUrl(exp.download_url);
                    notify("success", `Validated export ready (${exp.sha256.slice(0, 10)}...)`);
                  } catch (err) {
                    notify("error", err instanceof Error ? err.message : "Export failed");
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Export PDF
              </button>
              {lastExportUrl && (
                <a className="download-link" href={lastExportUrl} download>
                  Download
                </a>
              )}
            </>
          )}
        </div>
      </header>

      {toast && (
        <div className={`toast ${toast.kind}`} role="status" aria-live="polite">
          <span>{toast.text}</span>
          <button type="button" aria-label="Dismiss notification" onClick={() => setToast(null)}>×</button>
        </div>
      )}

      <div className="workspace">
        <aside className="sidebar">
          <h4>Documents</h4>
          {docs.length === 0 && <p className="muted">No PDFs uploaded yet.</p>}
          <ul className="doc-list">
            {docs.map((d) => {
              const isActive = activeDoc?.id === d.id;
              const isExpanded = Boolean(expandedDocs[d.id]);
              return (
                <li key={d.id} className={`doc-node ${isActive ? "active" : ""}`}>
                  <div className="doc-row">
                    <button
                      type="button"
                      className="doc-select"
                      aria-expanded={isExpanded}
                      onClick={() => {
                        if (isActive) {
                          setExpandedDocs((prev) => ({ ...prev, [d.id]: !prev[d.id] }));
                        } else {
                          loadDocAndPage(d.id, 0);
                        }
                      }}
                    >
                      <span className="doc-caret">{isExpanded ? "▾" : "▸"}</span>
                      <div className="doc-text">
                        <span className="doc-name">{d.file_name}</span>
                        <span className="doc-meta">
                          {d.locked ? "Locked" : `${d.page_count}p`} • v{d.current_version}
                        </span>
                      </div>
                    </button>
                    <button
                      type="button"
                      className="doc-del"
                      title="Delete document"
                      aria-label={`Delete ${d.file_name}`}
                      onClick={async (e) => {
                        e.stopPropagation();
                        removeLocalDocId(d.id);
                        try {
                          await deleteDocument(d.id);
                        } catch {
                          // Document may already be gone on ephemeral storage
                        }
                        if (isActive) {
                          setActiveDoc(null);
                          setPageIr(null);
                        }
                        refreshDocList();
                      }}
                    >
                      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                        <polyline points="3 6 5 6 21 6" />
                        <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" />
                        <path d="M10 11v6" />
                        <path d="M14 11v6" />
                        <path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" />
                      </svg>
                    </button>
                  </div>

                  {isExpanded && !d.locked && d.page_count > 0 && (
                    <div className="doc-drawer">
                      {isActive && (
                        <div className="drawer-actions">
                          <span>Pages</span>
                          <div className="mini-actions">
                            <button type="button" title="Insert page after current" disabled={busy} onClick={() => runEdit("insert_page", {})}>
                              +
                            </button>
                            <button
                              type="button"
                              title="Delete current page"
                              disabled={busy || d.page_count <= 1}
                              onClick={() => runEdit("delete_page", {})}
                            >
                              −
                            </button>
                          </div>
                        </div>
                      )}
                      <ul className="page-tree">
                        {Array.from({ length: d.page_count }, (_, idx) => (
                          <li key={idx}>
                            <button
                              type="button"
                              className={`tree-page-btn ${isActive && idx === pageIndex ? "active" : ""}`}
                              onClick={() => loadDocAndPage(d.id, idx)}
                            >
                              <img
                                loading="lazy"
                                src={thumbnailUrl(d.id, idx, d.current_version)}
                                alt={`Page ${idx + 1}`}
                              />
                              <span>Page {idx + 1}</span>
                            </button>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </aside>

        <main className="canvas-shell">
          <div className="canvas-area">
            {!activeDoc ? (
              <div
                className="empty-dropzone"
                onDragOver={(e) => e.preventDefault()}
                onDrop={(e) => {
                  e.preventDefault();
                  handleUpload(e.dataTransfer.files?.[0]);
                }}
              >
                <h2>Drop a PDF here to start editing</h2>
                <p>Supports native text, OCR for scanned pages, tables, images, and multi-page reflow.</p>
                <label className="upload-btn btn-primary" style={{ display: "inline-block", marginTop: 18, padding: "8px 16px" }}>
                  Choose PDF File
                  <input
                    type="file"
                    accept="application/pdf,.pdf"
                    hidden
                    onChange={(e) => handleUpload(e.target.files?.[0])}
                  />
                </label>
              </div>
            ) : activeDoc.locked ? (
              <form className="empty-dropzone" onSubmit={handleUnlock}>
                <h2>Password Protected PDF</h2>
                <p>Enter the authorized document password to inspect and edit {activeDoc.file_name}.</p>
                <div className="action-row" style={{ marginTop: 16 }}>
                  <input
                    type="password"
                    placeholder="Document password"
                    value={unlockPw}
                    onChange={(e) => setUnlockPw(e.target.value)}
                  />
                  <button type="submit" className="btn-primary" disabled={busy}>
                    Unlock
                  </button>
                </div>
              </form>
            ) : (
              <div className="canvas-scroller">
                {(activeDoc.warnings.length > 0 || (pageIr && pageIr.warnings.length > 0)) && (
                  <div className="doc-warnings">
                    {activeDoc.warnings.map((w, i) => <div key={`dw-${i}`}>⚠ {w}</div>)}
                    {pageIr?.warnings.map((w, i) => <div key={`pw-${i}`}>⚠ {w}</div>)}
                  </div>
                )}

                <PdfPageCanvas
                  pdfUrl={workingPdfUrl(activeDoc.id, activeDoc.current_version)}
                  pageIndex={pageIndex}
                  pageIr={pageIr}
                  scale={scale}
                  selectedId={selected?.id ?? null}
                  selectionScope={selectionScope}
                  draftTextPreview={draftTextPreview}
                  insertMode={insertMode}
                  pasteGhost={
                    clipboard?.item
                      ? {
                          width: clipboard.item.width,
                          height: clipboard.item.height,
                          label: clipboard.item.label,
                          copyScope: clipboard.item.copy_scope,
                          fillColor: clipboard.item.fill_color,
                          strokeColor: clipboard.item.stroke_color,
                        }
                      : null
                  }
                  moveResizeMode={moveResizeMode}
                  showOverlays={showOverlays}
                  onSelectElement={(el, scope) => {
                    setSelected(el);
                    setDraftTextPreview(null);
                    if (!el) {
                      setSelectionScope("box");
                    } else if (el.type === "text_block" && el.container) {
                      setSelectionScope(scope ?? "box");
                    } else {
                      setSelectionScope("box");
                    }
                  }}
                  onInsertAtPoint={handleInsertAtPoint}
                  onCommitElementGeometry={(el, newBbox, isMoveOnly, scope) => {
                    if (el.type === "text_block") {
                      runEdit(isMoveOnly ? "move_element" : "resize_element", { bbox: newBbox, scope }, el.id);
                    } else if (el.type === "table") {
                      runEdit(isMoveOnly ? "move_table" : "resize_table", { bbox: newBbox }, el.id);
                    } else if (el.type === "image") {
                      runEdit(
                        isMoveOnly ? "move_image" : "resize_image",
                        { bbox: newBbox, preserve_aspect_ratio: el.preserve_aspect_ratio ?? true },
                        el.id,
                      );
                    }
                  }}
                />
              </div>
            )}
          </div>

          {activeDoc && !activeDoc.locked && (
            <div className="canvas-hud" aria-label="Page navigation and zoom">
              <button
                type="button"
                disabled={busy || pageIndex <= 0}
                title="Previous page"
                onClick={() => loadDocAndPage(activeDoc.id, pageIndex - 1)}
              >
                ‹
              </button>
              <span className="hud-page">
                {pageIndex + 1} / {activeDoc.page_count}
              </span>
              <button
                type="button"
                disabled={busy || pageIndex >= activeDoc.page_count - 1}
                title="Next page"
                onClick={() => loadDocAndPage(activeDoc.id, pageIndex + 1)}
              >
                ›
              </button>

              <div className="sep" />

              <button
                type="button"
                title="Zoom out"
                onClick={() => setScale((s) => Number(Math.max(0.5, s - 0.1).toFixed(2)))}
              >
                −
              </button>
              <input
                type="range"
                aria-label="Zoom slider"
                className="zoom-slider"
                min={50}
                max={200}
                step={5}
                value={Math.round(scale * 100)}
                onChange={(e) => setScale(Number(e.target.value) / 100)}
              />
              <button
                type="button"
                title="Zoom in"
                onClick={() => setScale((s) => Number(Math.min(2.0, s + 0.1).toFixed(2)))}
              >
                +
              </button>
              <span className="hud-zoom">{Math.round(scale * 100)}%</span>
              {pageIr && (
                <button type="button" className="hud-fit" onClick={() => fitToWidth(pageIr)}>
                  Fit
                </button>
              )}
            </div>
          )}
        </main>

        <PropertiesPanel
          selected={selected}
          selectionScope={selectionScope}
          onChangeSelectionScope={setSelectionScope}
          onDraftTextChange={setDraftTextPreview}
          busy={busy}
          moveResizeMode={moveResizeMode}
          clipboardLabel={clipboard?.has_item ? clipboard.item?.label ?? null : null}
          onRunOcr={activeDoc && !activeDoc.locked ? handleRunOcr : undefined}
          onToggleMoveResizeMode={() => {
            setInsertMode("none");
            setMoveResizeMode((v) => !v);
          }}
          onCopySelected={activeDoc && !activeDoc.locked ? (el, scope) => handleCopyElement(el, scope) : undefined}
          onStartPasteMode={
            activeDoc && !activeDoc.locked && clipboard?.has_item
              ? () => {
                  setMoveResizeMode(false);
                  setInsertMode("paste");
                }
              : undefined
          }
          onPasteNow={
            activeDoc && !activeDoc.locked && clipboard?.has_item ? () => handlePasteElement() : undefined
          }
          onApplyTextEdit={(p) => {
            setDraftTextPreview(null);
            runEdit(
              "replace_text",
              {
                text: p.text,
                ...(p.fontSize !== undefined ? { font_size: p.fontSize } : {}),
                ...(p.fillColor !== undefined ? { fill_color: p.fillColor } : {}),
                ...(p.fontWeight !== undefined ? { font_weight: p.fontWeight } : {}),
                ...(p.italic !== undefined ? { italic: p.italic } : {}),
                ...(p.alignment !== undefined ? { alignment: p.alignment } : {}),
              },
              p.elementId,
            );
          }}
          onMoveResizeText={(id, bbox, scope) => runEdit("resize_element", { bbox, scope: scope ?? "box" }, id)}
          onDeleteText={(id) => runEdit("delete_element", {}, id)}
          onTableAction={(id, op, extra) => runEdit(op, extra ?? {}, id)}
          onImageMoveResize={(id, bbox, preserveAspect, cropNorm) =>
            runEdit("resize_image", { bbox, preserve_aspect_ratio: preserveAspect, crop_norm: cropNorm }, id)
          }
          onReplaceImage={handleReplaceImage}
          onDeleteImage={(id) => runEdit("delete_image", {}, id)}
        />

        {activeDoc && !activeDoc.locked && showHistory && (
          <aside className="history-right-drawer" aria-label="Version History">
            <div className="panel-header">
              <h3 style={{ margin: 0 }}>Version History</h3>
              <button type="button" onClick={() => setShowHistory(false)}>
                Close
              </button>
            </div>
            <p className="muted" style={{ margin: "4px 0 12px", fontSize: 12 }}>
              Current version: <strong>v{activeDoc.current_version}</strong>
            </p>
            <div className="history-list">
              {[...activeDoc.operations].reverse().map((op) => {
                const isCurr = activeDoc.current_version === op.version;
                return (
                  <button
                    key={op.operation_id}
                    type="button"
                    className={`history-row-btn ${isCurr ? "active" : ""}`}
                    disabled={busy || isCurr}
                    onClick={async () => {
                      await rollbackVersion(activeDoc.id, op.version);
                      await loadDocAndPage(activeDoc.id, pageIndex);
                    }}
                  >
                    <span className="history-ver">v{op.version}</span>
                    <span className="history-op">{op.operation_type}</span>
                    <span className="history-pg">p{op.page_index + 1}</span>
                  </button>
                );
              })}
              <button
                type="button"
                className={`history-row-btn ${activeDoc.current_version === 1 ? "active" : ""}`}
                disabled={busy || activeDoc.current_version === 1}
                onClick={async () => {
                  await rollbackVersion(activeDoc.id, 1);
                  await loadDocAndPage(activeDoc.id, pageIndex);
                }}
              >
                <span className="history-ver">v1</span>
                <span className="history-op">Original</span>
                <span className="history-pg">—</span>
              </button>
            </div>
          </aside>
        )}
      </div>
    </div>
  );
};
