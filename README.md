# PDFX Core

Browser-based Hybrid PDF Editor — preserving original PDF structures and unaffected content wherever practical while intelligently reflowing or reconstructing affected regions and pages when required.

## Current Phase
- **Milestone 0 — Repository & Technical Discovery** (see [status.md](./status.md) for live checklist).

## Planned Monorepo Structure
```text
PDFeditor/
├── PDFX_Core_Complete_PRD.html      # Baseline PRD & engineering spec
├── status.md                        # Key-point summary & implementation checklist
├── docs/
│   ├── architecture.md              # Logical services, adapter boundaries, hybrid engine flow
│   ├── architecture-decisions/      # ADRs (stack, PDF engine selection)
│   ├── api/                         # API v1 contract draft
│   ├── data-model/                  # IR v1.0 typed schema & coordinate conventions
│   ├── library-evaluation/          # PDF library matrix & license review
│   └── security/                    # Risk register & open product decisions
├── apps/web/                        # React + TypeScript + PDF.js frontend (Milestone 1+)
├── services/api/                    # FastAPI + Pydantic backend API (Milestone 1+)
├── services/pdf_engine/             # Adapter-isolated PDF analysis, geometry, layout & export (Milestone 0 spike+)
└── sample_documents/                # Synthetic & legally clear test corpus (Milestone 0+)
```

## Documentation
- [Project Status & Checklist](./status.md)
- [Architecture Overview](./docs/architecture.md)
- [ADR 0001: Initial Stack & PDF Engine Strategy](./docs/architecture-decisions/0001-initial-stack-and-pdf-engine.md)
- [PDF Library & License Evaluation](./docs/library-evaluation/pdf-libraries-and-licenses.md)
- [Intermediate Representation (IR) v1.0 Draft](./docs/data-model/ir-schema-v1.md)
- [API v1 Contract Draft](./docs/api/openapi-v1-draft.md)
- [Risk Register & Open Questions](./docs/security/risk-register.md)
