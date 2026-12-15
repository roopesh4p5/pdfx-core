from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
PDF_ENGINE_DIR = ROOT_DIR / "services" / "pdf_engine"
API_DIR = ROOT_DIR / "services" / "api"

for p in (str(PDF_ENGINE_DIR), str(API_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.main import app  # noqa: E402, F401
