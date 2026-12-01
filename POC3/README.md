# POC3: Three-Layer Dual-Scope Financial Metrics Extractor

Extracts **37 target financial metrics** across both **Consolidated** and **Standalone** scopes from corporate Annual Report PDFs using a single Gemini Files API upload (`file_uri`) shared across:

1. **Layer 0 — Presence Pre-Screening ([decisions_l0.py](decisions_l0.py))**:
   - Single batched `gemini-decision-1` call (`v1beta/decisions`, `0` output tokens, cloud `page_options` slicing if `> 130` pages).
   - Uses exact per-metric definitions, synonyms (`accept`), and trap exclusions (`reject`) from [metrics.py](metrics.py) + [prompt.py](prompt.py).
   - Shortlists metrics with `P(present) >= 0.15` + always includes the 2 mandatory CARO Clause (xvii) metrics (`Cash Loss`, `Cash Loss Incurrence Status`), cutting Layer 1 API calls by **~72%** with **100% recall** on benchmarks.
2. **Layer 1 — Exhaustive Candidate Harvesting ([extractor.py](extractor.py))**:
   - `gemini-3.1-flash-lite` with Context Caching over the same uploaded PDF, harvesting all candidate mentions, verbatim text, page proofs, and scope clues for shortlisted metrics.
3. **Layer 2 — Verification & Precision Selection ([decisions_l2.py](decisions_l2.py) + [extractor.py](extractor.py))**:
   - **`--l2-mode hybrid` (Recommended):** Single batched `gemini-decision-1` call over the complete PDF (cloud-sliced if `> 130` pages) verifying scope, definition compliance, and winner selection; selectively escalates only low-confidence slots (`P < 0.85`) to Flash-Lite L2.
   - **`--l2-mode decisions`:** 100% Decisions API Layer 2.
   - **`--l2-mode flash`:** Legacy per-metric Flash-Lite Layer 2.
4. **Deterministic Firewalls & Export ([extractor.py](extractor.py), [excel_export.py](excel_export.py), [merge_results.py](merge_results.py))**:
   - Python-level accounting guards (PBT vs. EBIT/EBITDA, duplicate margin exclusion, Adjusted EBITDA keyword check, Consolidated CARO firewall) → 4-sheet `_POC3.xlsx` + `_POC3.json` + Master merged database.

---

## Directory Structure

```text
POC3/
├── extractor.py            # Core L0 + L1 + L2 extraction pipeline & CLI
├── decisions_l0.py         # Layer 0 Decisions API presence pre-screener
├── decisions_l2.py         # Layer 2 Decisions API verification (URI reuse + cloud page slicing)
├── prompt.py               # Centralized L0, L1, and L2 prompt templates
├── metrics.py              # Canonical 37 metric definitions, synonyms, and accounting firewalls
├── models.py               # Pydantic schemas (CandidateMetricPOC3, FinalizedMetricPOC3)
├── gemini_client.py        # Sync/async Gemini client factory (AI Studio & Vertex AI)
├── preprocessor.py         # >50 MB Ghostscript / PyMuPDF dynamic chunking fallback
├── chunker.py              # PyMuPDF page-count & chunking utilities
├── excel_export.py         # 4-sheet openpyxl workbook exporter
├── merge_results.py        # Master database merger (dynamically synced with metrics.py)
├── run_directory.py        # Multi-company directory batch runner
├── orchestrator.py         # Decoupled producer/consumer orchestrator (planned SQLite upgrade)
├── state_manager.py        # Pipeline state tracker
├── live_tracker.py         # Live run status writer
├── dashboard.py            # Terminal live progress dashboard
├── paths.py                # Path & FY derivation utilities
├── test_decisions_l0.py    # Layer 0 recall & threshold benchmark harness
├── test_decisions_l2.py    # Layer 2 Decisions API regression benchmark harness
└── AGENTS.md               # Engineering guidelines & SOPs
```

---

## Quick Usage

```bash
source .nair/bin/activate

# Recommended production mode (L0 pre-screen + Hybrid Decisions L2)
python POC3/extractor.py \
  --pdf "pdfs_small/A P L Apollo Tubes Ltd/13.pdf" \
  --company "A P L Apollo Tubes Ltd" \
  --year FY13 \
  --l0-prescreen \
  --l2-mode hybrid

# Batch directory run
python POC3/run_directory.py --dir pdfs_small --l0-prescreen --l2-mode hybrid

# Merge all completed _POC3.xlsx files into a Master workbook
python POC3/merge_results.py --dir pdfs --suffix _POC3 --out Master_Financial_Metrics.xlsx
```

For full cost projections, bracket breakdowns, and benchmark findings, see [../analysis/DECISIONS_API_COST_AND_ARCHITECTURE.md](../analysis/DECISIONS_API_COST_AND_ARCHITECTURE.md).
