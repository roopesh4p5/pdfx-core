# API v1 Contract (Prototype)

**Base Prefix:** `/api/v1` (single-user local prototype, no auth headers required).

## Endpoints

| Method | Path | Purpose | Milestone |
| --- | --- | --- | --- |
| `GET` | `/api/v1/health` | Health check | M1 |
| `POST` | `/api/v1/documents` | Upload PDF, validate signature & parseability, save immutable original, run initial metadata & optional analysis | M1 |
| `GET` | `/api/v1/documents` | List uploaded documents | M1 |
| `GET` | `/api/v1/documents/{document_id}` | Get document metadata, warnings, version, analysis status | M1 |
| `GET` | `/api/v1/documents/{document_id}/original` | Stream immutable original PDF bytes for PDF.js | M1 |
| `GET` | `/api/v1/documents/{document_id}/thumbnail?page=0` | Render & return PNG thumbnail for a page via `pypdfium2` | M1 |
| `DELETE` | `/api/v1/documents/{document_id}` | Delete document workspace from `data/` | M1 |
| `POST` | `/api/v1/documents/{document_id}/analysis` | Run/re-run PDF analysis & build IR v1.0 | M2 |
| `GET` | `/api/v1/documents/{document_id}/analysis` | Get document analysis summary & page list | M2 |
| `GET` | `/api/v1/documents/{document_id}/pages/{page_index}` | Get page geometry + typed IR elements (`0`-based index) | M2 |
| `POST` | `/api/v1/documents/{document_id}/edits` | Apply structured edit operation (M3) | M3 |
| `POST` | `/api/v1/documents/{document_id}/undo` | Undo last edit (M4) | M4 |
| `POST` | `/api/v1/documents/{document_id}/redo` | Redo last undone edit (M4) | M4 |
| `POST` | `/api/v1/documents/{document_id}/exports` | Generate & independently validate exported PDF (M3) | M3 |
| `GET` | `/api/v1/documents/{document_id}/exports/{export_id}/download` | Download validated exported PDF (M3) | M3 |

## Error Response Shape
```json
{
  "error": {
    "code": "INVALID_FILE",
    "message": "Uploaded file is not a valid PDF.",
    "request_id": "req-uuid",
    "details": {}
  }
}
```
