# POC3: Three-Layer Dual-Scope Financial Metrics Extractor

Extracts **37 target financial metrics** across both **Consolidated** and **Standalone** scopes from corporate Annual Report PDFs using a single Gemini Files API upload (`file_uri`) shared across:

1. **Layer 0 — Presence Pre-Screening (`core/decisions_l0.py`)**:
   - Single batched `gemini-decision-1` call (`0` output tokens, cloud `page_options` slicing if `> 130` pages).
   - Shortlists metrics with `P(present) >= 0.15` + always includes the 2 mandatory CARO Clause (xvii) metrics (`Cash Loss`, `Cash Loss Incurrence Status`), cutting Layer 1 calls by **~72%** with **100% recall** on benchmarks.
2. **Layer 1 — Exhaustive Candidate Harvesting (`core/extractor.py`)**:
   - `gemini-3.1-flash-lite` with Context Caching over the same uploaded PDF.
3. **Layer 2 — Verification & Precision Selection (`core/decisions_l2.py` + `core/extractor.py`)**:
   - **`--l2-mode hybrid` (Recommended):** Single batched `gemini-decision-1` call over the complete PDF (cloud-sliced if `> 130` pages), escalating only low-confidence slots (`P < 0.85`) to Flash-Lite L2.
   - **`--l2-mode decisions`:** 100% Decisions API Layer 2.
   - **`--l2-mode flash`:** Legacy per-metric Flash-Lite Layer 2.
4. **Deterministic Firewalls & Export (`export/excel_export.py`, `export/merge_results.py`)**:
   - Python accounting guards → 4-sheet `_POC3.xlsx` + `_POC3.json` + Master merged database.

---

## Package Structure

```text
POC3/
├── core/                         # Extraction engine, LLM layers & schemas
│   ├── extractor.py              # Core L0 + L1 + L2 extraction engine
│   ├── decisions_l0.py           # Layer 0 Decisions API presence pre-screener
│   ├── decisions_l2.py           # Layer 2 Decisions API verification (URI + cloud slicing)
│   ├── prompt.py                 # Centralized L0, L1, and L2 prompt templates
│   ├── metrics.py                # Canonical 37 metric definitions & accounting rules
│   ├── models.py                 # Pydantic schemas (CandidateMetricPOC3, FinalizedMetricPOC3)
│   └── gemini_client.py          # Sync/async Gemini client factory (AI Studio / Vertex AI)
│
├── pipeline/                     # Orchestration, state DB, PDF prep & live monitoring
│   ├── orchestrator.py           # Decoupled producer/consumer orchestrator
│   ├── state_manager.py          # Pipeline state & DB operations
│   ├── preprocessor.py           # >50 MB Ghostscript / PyMuPDF fallback
│   ├── chunker.py                # PyMuPDF page-count & local chunking utilities
│   ├── paths.py                  # Path & FY derivation utilities
│   ├── live_tracker.py           # Live run status writer
│   └── dashboard.py              # Terminal live progress dashboard
│
├── export/                       # Deliverables & master database merger
│   ├── excel_export.py           # 4-sheet openpyxl workbook exporter
│   └── merge_results.py          # Master Consolidated/Standalone DB merger
│
├── scripts/                      # Runnable CLI entry points & benchmarks
│   ├── run_pdf.py                # Single PDF or single company folder CLI
│   ├── run_directory.py          # Multi-company parallel directory runner
│   ├── test_decisions_l0.py      # Layer 0 recall & threshold benchmark
│   └── test_decisions_l2.py      # Layer 2 regression benchmark
│
├── docs/                         # Forensic audit findings & visual verification SOPs
└── results/                      # Saved run outputs
```

---

## Quick Usage

```bash
source .nair/bin/activate

# Single PDF (recommended production mode: L0 pre-screen + Hybrid Decisions L2)
python POC3/scripts/run_pdf.py \
  --pdf "pdfs_small/A P L Apollo Tubes Ltd/13.pdf" \
  --company "A P L Apollo Tubes Ltd" \
  --year FY13 \
  --l0-prescreen \
  --l2-mode hybrid

# Multi-company directory batch
python POC3/scripts/run_directory.py --dir pdfs_small --l0-prescreen --l2-mode hybrid

# Merge all completed _POC3.xlsx files into a Master workbook
python POC3/export/merge_results.py --dir pdfs --suffix _POC3 --out Master_Financial_Metrics.xlsx
```

For full cost projections, bracket breakdowns, and benchmark findings, see [../analysis/DECISIONS_API_COST_AND_ARCHITECTURE.md](../analysis/DECISIONS_API_COST_AND_ARCHITECTURE.md).
