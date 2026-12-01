# Autonomous Financial Forensic Extraction via Dual-Scope Multimodal Architectures

## Abstract

Extracting granular financial metrics from historical Annual Reports presents a significant challenge due to extreme document length (100–740+ pages), dense multi-column layouts, embedded charts, and specialized accounting terminology. Traditional extraction pipelines relying on OCR, regular expressions, or chunked RAG frequently fail when confronted with unstructured footnotes, split tables, and the mandatory requirement to isolate **Consolidated** versus **Standalone** entity scopes.

This paper presents a three-layer hybrid multimodal architecture combining **`gemini-3.1-flash-lite`** (native multimodal PDF understanding with context caching) and **`gemini-decision-1`** (calibrated probability classification with server-side cloud page slicing), reinforced by deterministic Python accounting firewalls. Across a visually audited benchmark of **68 complex Annual Reports (311 non-null disclosures)** and a reproducible JSON evaluation benchmark (**78 company-year documents, 514 verified disclosures**), this architecture achieves **98.71% verified forensic accuracy** across 37 financial metrics while eliminating over **72%** of redundant extraction queries.

### Key Performance Highlights

- **Models:** `gemini-3.1-flash-lite` (Multimodal Extraction & Escalation) + `gemini-decision-1` (Calibrated Presence Pre-Screening & Verification)
- **Verified Forensic Accuracy:** **98.71%** (Batch 3 human visual audit: 68 PDFs, 311 non-null metrics)
- **Layer 0 Pre-Screening Recall:** **100.0%** finalized recall across 370 metric checks (**−72.2%** Layer 1 calls pruned)
- **Hybrid Layer 2 E2E Exact Match:** **100.0%** (74/74 dual-scope slots vs. full-LLM baseline)
- **Metrics Processed:** 37 canonical financial metrics across **Dual Scope (Consolidated & Standalone)**
- **Reproducible Evaluation Benchmark:** `eval/golden_eval_dataset.json` (78 documents, 32 companies, 514 verified ground-truth disclosures)

---

## 1. Introduction & Primary Objective

The core objective of this architecture is to autonomously scan and interpret massive corporate Annual Report PDFs to determine exactly which of our 37 target financial metrics are explicitly disclosed by a company in a given fiscal year, along with full page-level provenance.

Crucially, the system definitively isolates and classifies every disclosure into two distinct entity scopes:

- **Consolidated Financials:** Group-level performance including parent and subsidiaries.
- **Standalone Financials:** Parent-entity performance excluding subsidiaries.

This architecture bridges the gap between unstructured regulatory filings and research-grade quantitative datasets without requiring manual human traversal.

---

## 2. Background: Limitations of Traditional Extraction

Historically, financial extraction pipelines relied on OCR coupled with regex or chunked Retrieval-Augmented Generation (RAG). These methods fail systematically on Annual Reports due to:

- **Spatial Blindness:** OCR flattens complex tables into linear text, destroying row-column alignment across multi-year and dual-scope grids.
- **Semantic Rigidity:** Pattern matching cannot distinguish management-defined non-GAAP metrics (e.g., *Adjusted EBITDA*, *Core Earnings*) from statutory line items (e.g., *Profit Before Tax*, *Reported PAT*).
- **Scope Collisions:** Traditional fixed-size chunking severs tables from their running page headers and footnotes, causing Standalone figures or subsidiary notes to contaminate Consolidated datasets.

---

## 3. Methodology: Native Multimodal Processing & Cloud Slicing

To overcome spatial and semantic limitations, the pipeline uploads each PDF **once** via the Gemini Files API and reuses the single cloud URI across all stages:

### 3.1 Native PDF Vision Processing
Rather than converting PDFs to lossy plain text, the Gemini API renders each page natively as combined visual and textual tokens—preserving charts, infographics, nested tables, and running page headers across the entire document.

### 3.2 Server-Side Cloud Page Slicing (`page_options`)
For ultra-long conglomerate filings (400–740+ pages), the pipeline leverages server-side cloud `page_options` slicing directly over the uploaded Files API URI. Overlapping balanced slices are evaluated concurrently in the cloud without local PDF splitting or duplicate uploads, ensuring complete document coverage within context limits.

### 3.3 Domain Knowledge & Accounting Reasoning
By combining multimodal vision with structured accounting rules (Ind AS / Schedule III, IGAAP, IFRS, and CARO 2020), the system verifies not only printed numbers but also whether required exclusions (Depreciation, Finance Costs, Tax, Exceptional Items) match each metric's exact definition.

---

## 4. Architectural Innovation: Calibrated Per-Metric Attention

A naive approach—asking an LLM to extract all 37 metrics in a single prompt across a 500-page PDF—suffers from severe attention degradation and missed disclosures.

We solve this through **Calibrated Per-Metric Attention**:

1. **Calibrated Pre-Screening (Layer 0):** Before running per-metric extraction, a specialized classification model (`gemini-decision-1`) evaluates all non-statutory target metrics in a single shared-input pass using each metric's full definition, accepted synonyms, and trap exclusions.
2. **Dedicated Single-Metric Focus (Layer 1):** Only shortlisted metrics (plus mandatory statutory CARO metrics) are queried individually against the cached PDF, dedicating 100% of the model's attention to one metric at a time while cutting redundant API calls by over **72%**.

---

## 5. The Three-Layer Extraction & Verification Workflow

### Layer 0: Calibrated Presence Pre-Screening (`gemini-decision-1`)
Using the uploaded PDF's Files API URI, Layer 0 evaluates calibrated presence probabilities (`0.01` to `0.99`) across the document's tables, notes, charts, and narratives. Metrics meeting the conservative recall threshold (`P >= 0.15`), along with mandatory statutory CARO Clause (xvii) metrics (*Cash Loss* and *Cash Loss Incurrence Status*), advance to Layer 1.

### Layer 1: Exhaustive Candidate Harvesting (`gemini-3.1-flash-lite`)
For each shortlisted metric, the model scans the full cached PDF cover-to-cover and harvests **all** candidate mentions across both Consolidated and Standalone sections—recording the numerical value, declared unit, physical page number, printed page number, source type (`AUDITED_TABLE`, `NOTES_TABLE`, `MD&A`, `INFOGRAPHIC`, etc.), verbatim text, surrounding line proofs, and visual scope conviction proof.

### Layer 2: Hybrid Calibrated Verification & Precision Finalization
All harvested candidates are evaluated in a single batched `gemini-decision-1` pass over the complete PDF (reusing the same Files API URI, with concurrent cloud `page_options` slicing for large reports):

- **Scope Classification (`choice`):** Verifies `Consolidated` vs. `Standalone` vs. `Invalid_Scope` directly against running page headers and table titles.
- **Definition & Firewall Check (`noul`):** Scores strict compliance with accounting rules and target fiscal year.
- **Authority Winner Selection (`choice`):** Ranks surviving candidates by statutory precedence (`AUDITED_TABLE > NOTES_TABLE > MD&A_TABLE > NARRATIVE/CHARTS`).
- **Confidence-Gated Escalation:** Any slot with borderline confidence (`P < 0.85`) is selectively escalated to `gemini-3.1-flash-lite` for deep 4-step forensic auditing, preserving maximum precision on ambiguous accounting edge cases.

### Deterministic Post-Processing Firewalls (Code-Level Safeguards)
Before writing final outputs, deterministic Python guards enforce hard accounting invariants:

- **Schedule III PBT Safety Net:** Rejects statutory *Profit Before Tax* mistakenly captured as *EBIT* or *EBITDA*.
- **EBIT vs. EBITDA Margin Duplicate Guard:** Prevents identical margin values from populating both fields.
- **Adjusted EBITDA Keyword Firewall:** Rejects *Adjusted EBITDA* equal to unadjusted *EBITDA* unless explicit adjustment keywords exist in the verbatim source text.
- **Consolidated CARO Exclusion:** Automatically blocks Standalone CARO Clause (xvii) cash-loss certifications from leaking into Consolidated disclosures.

---

## 6. The Intelligence Engine: Metric Metadata Dictionary

All 37 target metrics are governed by a centralized Metric Metadata Dictionary injected across Layers 0, 1, and 2:

- **Explicit Financial Definitions:** Strict accounting boundaries (e.g., *Normalized Earnings* must be post-tax and post-interest).
- **Accept Lists (Synonyms):** Valid corporate aliases (e.g., `PBIT`, `Operating EBITDA`, `Profit before Finance Costs, Depreciation and Exceptional Items`).
- **Reject Lists (False-Positive Traps):** Explicit lookalike exclusions (e.g., banning *Reported PAT* when targeting *Core Earnings*).
- **Layer 2 Accounting Firewalls:** Step-by-step verification checks for depreciation, finance costs, exceptional items, and REIT/Trust parity.

---

## 7. Forensic Verification, Evaluation Dataset & Accuracy Measurement

### Measurement Methodology (TP / FP / FN)
Accuracy is evaluated via Phase 3 Human-in-the-Loop Visual Audits—loading the physical PDF pages and cross-referencing every extracted value against raw tables and headers:

- **True Positive (TP):** Exact numerical match, verified entity scope (Consolidated vs. Standalone), valid fiscal year, and full compliance with accounting boundary rules.
- **False Positive (FP):** Incorrect figure, scope collision (e.g., Standalone or Segment figure placed in Consolidated), or accounting trap violation.
- **False Negative (FN):** Pipeline returns null when a human auditor verifies the metric is explicitly disclosed in the report.

### Golden Evaluation Dataset (`eval/golden_eval_dataset.json`)
To provide transparent, reproducible proof of system performance without redistributing proprietary PDFs, we compiled a self-contained JSON evaluation dataset (`eval/golden_eval_dataset.json`) covering:

- **78 company-year Annual Reports** across **32 diverse corporate entities** (21 Small, 47 Medium, 10 Large reports up to 739 pages).
- **514 verified non-null ground-truth disclosures** (**231 Consolidated** and **283 Standalone**), each paired with physical page number, source type, table/section reference, and verbatim text proof.

### Verified Benchmark Results

| Validation Study | Scope | Key Metric | Result |
| :--- | :--- | :--- | :--- |
| **Batch 3 Human Visual Audit** | 68 complex PDFs, 311 non-null metrics | Forensic Accuracy (TP rate) | **98.71%** |
| **Layer 0 Pre-Screen Benchmark** | 10 Small + Medium PDFs (370 metric checks) | Finalized & L1 Candidate Recall | **100.0% (43/43 & 70/70)** with **−72.2%** L1 calls |
| **Hybrid Layer 2 E2E Validation** | Dual-scope 74-slot comparison vs. Flash-Lite L2 | Exact Slot Agreement | **100.0% (74/74)** |
| **Large-PDF Cloud Slicing Test** | 721-page Annual Report (Adani Ports FY23) | Pre-escalation Agreement | **97.3% (72/74)**, 0 local chunking |

---

## 8. Conclusion

By unifying native multimodal PDF vision (`gemini-3.1-flash-lite`), calibrated probability pre-screening and verification (`gemini-decision-1`), server-side cloud page slicing, a structured 37-metric Metadata Dictionary, and deterministic Python accounting firewalls, this architecture delivers **98.71%** verified dual-scope forensic accuracy with full page-level provenance—replacing hundreds of hours of manual financial auditing at scale.
