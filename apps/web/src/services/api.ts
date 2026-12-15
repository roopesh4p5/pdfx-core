import type { DocumentDetail, DocumentListItem, EditHistoryEntry, PageIR } from "../types/ir";

const BASE = "/api/v1";

export class ApiError extends Error {
  code: string;
  details: Record<string, unknown>;

  constructor(code: string, message: string, details: Record<string, unknown> = {}) {
    super(message);
    this.code = code;
    this.details = details;
  }
}

async function handleJson<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let payload: { error?: { code?: string; message?: string; details?: Record<string, unknown> } } = {};
    try {
      payload = await res.json();
    } catch {
      throw new ApiError("HTTP_ERROR", `Request failed with status ${res.status}`);
    }
    throw new ApiError(
      payload.error?.code ?? "HTTP_ERROR",
      payload.error?.message ?? `Request failed (${res.status})`,
      payload.error?.details ?? {},
    );
  }
  return res.json() as Promise<T>;
}

export async function listDocuments(docIds?: string[]): Promise<DocumentListItem[]> {
  if (docIds !== undefined) {
    if (docIds.length === 0) return [];
    const res = await fetch(`${BASE}/documents?ids=${encodeURIComponent(docIds.join(","))}`);
    return handleJson<DocumentListItem[]>(res);
  }
  const res = await fetch(`${BASE}/documents`);
  return handleJson<DocumentListItem[]>(res);
}

export async function uploadDocument(file: File, password?: string): Promise<{ id: string; locked?: boolean }> {
  const form = new FormData();
  form.append("file", file);
  if (password) form.append("password", password);
  const res = await fetch(`${BASE}/documents`, { method: "POST", body: form });
  return handleJson<{ id: string; locked?: boolean }>(res);
}

export async function unlockDocument(docId: string, password: string): Promise<void> {
  const res = await fetch(`${BASE}/documents/${docId}/unlock`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password }),
  });
  await handleJson(res);
}

export async function getDocument(docId: string): Promise<DocumentDetail> {
  const res = await fetch(`${BASE}/documents/${docId}`);
  return handleJson<DocumentDetail>(res);
}

export async function deleteDocument(docId: string): Promise<void> {
  const res = await fetch(`${BASE}/documents/${docId}`, { method: "DELETE" });
  await handleJson<{ status: string }>(res);
}

export async function getPageIR(
  docId: string,
  pageIndex: number,
): Promise<{ document_version: number; page: PageIR }> {
  const res = await fetch(`${BASE}/documents/${docId}/pages/${pageIndex}`);
  return handleJson<{ document_version: number; page: PageIR }>(res);
}

export async function runOcr(
  docId: string,
  pageIndex?: number,
): Promise<{ document_version: number; recognized_blocks: number }> {
  const res = await fetch(`${BASE}/documents/${docId}/ocr`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ page_index: pageIndex ?? null, dpi: 200 }),
  });
  return handleJson(res);
}

export async function uploadImageAsset(docId: string, file: File): Promise<{ asset_name: string }> {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`${BASE}/documents/${docId}/images`, { method: "POST", body: form });
  return handleJson(res);
}

export async function applyEdit(
  docId: string,
  body: {
    operation_id: string;
    base_document_version: number;
    page_index: number;
    target_element_id?: string;
    operation_type: string;
    payload: Record<string, unknown>;
    options?: Record<string, unknown>;
  },
): Promise<{
  document_version: number;
  element_id?: string | null;
  layout_strategy: string;
  affected_pages: number[];
  warnings: string[];
  can_undo: boolean;
  can_redo: boolean;
}> {
  const res = await fetch(`${BASE}/documents/${docId}/edits`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return handleJson(res);
}

export interface ClipboardSummary {
  has_item: boolean;
  item: {
    element_type: "text_block" | "table" | "image";
    copy_scope?: "box" | "content";
    label: string;
    source_document_id: string;
    source_page_index: number;
    width: number;
    height: number;
    fill_color?: string | null;
    stroke_color?: string | null;
  } | null;
}

export async function getClipboard(): Promise<ClipboardSummary> {
  const res = await fetch(`${BASE}/clipboard`);
  return handleJson<ClipboardSummary>(res);
}

export async function copyElement(
  documentId: string,
  pageIndex: number,
  elementId: string,
  copyScope: "box" | "content" = "box",
): Promise<ClipboardSummary> {
  const res = await fetch(`${BASE}/clipboard/copy`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      document_id: documentId,
      page_index: pageIndex,
      element_id: elementId,
      copy_scope: copyScope,
    }),
  });
  return handleJson<ClipboardSummary>(res);
}

export async function pasteElement(
  docId: string,
  body: {
    operation_id: string;
    base_document_version: number;
    page_index: number;
    x?: number;
    y?: number;
  },
): Promise<{
  document_version: number;
  element_id?: string | null;
  layout_strategy: string;
  affected_pages: number[];
  warnings: string[];
  can_undo: boolean;
  can_redo: boolean;
}> {
  const res = await fetch(`${BASE}/documents/${docId}/paste`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return handleJson(res);
}

export async function getEditHistory(docId: string): Promise<{
  current_version: number;
  operations: EditHistoryEntry[];
}> {
  const res = await fetch(`${BASE}/documents/${docId}/edits`);
  return handleJson(res);
}

export async function rollbackVersion(docId: string, targetVersion: number): Promise<{ document_version: number }> {
  const res = await fetch(`${BASE}/documents/${docId}/rollback`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target_version: targetVersion }),
  });
  return handleJson(res);
}

export async function undoEdit(docId: string): Promise<{ document_version: number; can_undo: boolean; can_redo: boolean }> {
  const res = await fetch(`${BASE}/documents/${docId}/undo`, { method: "POST" });
  return handleJson(res);
}

export async function redoEdit(docId: string): Promise<{ document_version: number; can_undo: boolean; can_redo: boolean }> {
  const res = await fetch(`${BASE}/documents/${docId}/redo`, { method: "POST" });
  return handleJson(res);
}

export async function exportDocument(docId: string): Promise<{
  export_id: string;
  valid: boolean;
  download_url: string;
  sha256: string;
}> {
  const res = await fetch(`${BASE}/documents/${docId}/exports`, { method: "POST" });
  return handleJson(res);
}

export function workingPdfUrl(docId: string, version: number): string {
  return `${BASE}/documents/${docId}/working-pdf?v=${version}`;
}

export function thumbnailUrl(docId: string, pageIndex: number, version: number): string {
  return `${BASE}/documents/${docId}/thumbnail?page=${pageIndex}&v=${version}`;
}
