# Autonomous Financial Forensic Extraction via Dual-Scope Multimodal Architectures

## Abstract

Extracting granular financial metrics from historical Annual Reports presents a significant challenge due to extreme document length (100–740+ pages), dense multi-column layouts, embedded charts, and specialized accounting terminology. Traditional extraction pipelines relying on OCR, regular expressions, or chunked RAG frequently fail when confronted with unstructured footnotes, split tables, and the mandatory requirement to isolate **Consolidated** versus **Standalone** entity scopes.

This paper presents a **two-layer hybrid multimodal architecture** combining **`gemini-3.1-flash-lite`** (native multimodal PDF understanding with context caching across all 37 target metrics) and **`gemini-decision-1`** (calibrated probability verification with server-side cloud page slicing and confidence-gated escalation back to `gemini-3.1-flash-lite`), reinforced by **five deterministic Python accounting firewalls**. Across a human visually audited benchmark of **68 complex Annual Reports (311 non-null disclosures)** and a reproducible JSON evaluation benchmark (**78 company-year documents, 514 verified disclosures**), this architecture achieves **98.71% verified forensic accuracy**, **100.0% direct verification precision** on `gemini-decision-1` accepts, and **100.0% presence-matrix precision** on stress-test filings across 37 canonical financial metrics.

### Key Performance Highlights

- **Models:** `gemini-3.1-flash-lite` (Full-Catalog Multimodal Harvesting & Borderline Escalation) + `gemini-decision-1` (Calibrated Hybrid Verification)
- **Verified Forensic Accuracy:** **98.71%** (Batch 3 human visual audit: 68 PDFs, 311 non-null metrics)
- **`gemini-decision-1` Direct Verification Precision:** **100.0%** (**7/7** direct accepts verified correct, **0** false positives)
- **Hardest Stress-Test Visual Audit (with Firewalls):** **100.0%** (**20/20**) presence-matrix precision and **95.0%** (**19/20**) strict numeric precision across 4 multi-hundred-page filings (*Wipro FY23*, *APL Apollo FY18*, *3M India FY22*, *Adani Enterprises FY18*)
- **Rare Sector-Metric Recall:** **100.0%** recall verified on *Bookings* (`ABB FY18`, `Easy Trip FY22`), *Adjusted Revenue* (`Easy Trip FY22`), and *Constant Currency Revenue Growth* (`Wipro FY23`)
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
For ultra-long conglomerate filings (130–740+ pages), the verification layer leverages server-side cloud `page_options` slicing directly over the uploaded Files API URI. Overlapping balanced slices are evaluated concurrently in the cloud without local PDF splitting or duplicate uploads, ensuring complete document coverage within context limits.

### 3.3 Domain Knowledge & Accounting Reasoning
By combining multimodal vision with structured accounting rules (Ind AS / Schedule III, IGAAP, IFRS, and CARO 2020), the system verifies not only printed numbers but also whether required exclusions (Depreciation, Finance Costs, Tax, Exceptional Items) match each metric's exact definition.

---

## 4. Architectural Innovation: Exhaustive Per-Metric Attention

A naive approach—asking an LLM to extract all 37 metrics in a single prompt across a 500-page PDF—suffers from severe attention degradation and missed disclosures. Conversely, aggressive pre-filtering risks dropping subtle disclosures buried in single footnote sentences or MD&A tables.

We solve this through **Exhaustive Per-Metric Attention**:

1. **Zero-Drop Full-Catalog Focus (Layer 1):** Every single one of the **37 canonical target metrics** is queried individually against the context-cached PDF, dedicating 100% of the model's attention to one metric definition at a time and eliminating pre-screening recall loss.
2. **Calibrated Hybrid Verification (Layer 2):** Instead of trusting a single generation pass, all harvested candidates are cross-examined by `gemini-decision-1` against the native PDF, with automatic escalation (`P < 0.85`) back to `gemini-3.1-flash-lite` for borderline accounting edge cases, followed by deterministic Python firewalls.

---

## 5. The Two-Layer Extraction & Verification Workflow

### Layer 1: Exhaustive Candidate Harvesting (`gemini-3.1-flash-lite`)
For each of the **37 target metrics**, the model scans the full cached PDF cover-to-cover and harvests **all** candidate mentions across both Consolidated and Standalone sections—recording the numerical value, declared unit, physical page number, printed page number, source type (`AUDITED_TABLE`, `NOTES_TABLE`, `MD&A`, `INFOGRAPHIC`, etc.), verbatim text, surrounding line proofs, and visual scope conviction proof.

### Layer 2: Hybrid Calibrated Verification & Precision Finalization
For every metric with harvested candidates, candidates are evaluated by `gemini-decision-1` over the uploaded Files API URI (with concurrent cloud `page_options` slicing for reports exceeding 130 pages):

- **Scope Classification (`choice`):** Verifies `Consolidated` vs. `Standalone` vs. `Invalid_Scope` directly against running page headers and table titles.
- **Definition & Firewall Check (`noul`):** Scores strict compliance with accounting rules and target fiscal year.
- **Authority Winner Selection (`choice`):** Ranks surviving candidates by statutory precedence (`AUDITED_TABLE > NOTES_TABLE > MD&A_TABLE > NARRATIVE/CHARTS`).
- **Confidence-Gated Escalation:** Whenever any in-scope candidate exhibits borderline confidence (`P < 0.85`), or whenever `gemini-decision-1` assigns low confidence to an in-scope selection, the slot automatically escalates to `gemini-3.1-flash-lite` for deep 4-step forensic auditing, preserving maximum precision on ambiguous accounting edge cases.

### Deterministic Post-Processing Firewalls (5 Code-Level Safeguards)
Before writing final outputs, deterministic Python guards enforce hard accounting invariants identically across both Consolidated and Standalone scopes:

1. **Schedule III PBT Safety Net:** Rejects statutory *Profit Before Tax* mistakenly captured as *EBIT* or *EBITDA*.
2. **Pre-Depreciation `EBIT` / `Adjusted EBIT` & Duplicate Firewall:** Rejects *EBIT* or *Adjusted EBIT* sourced from pre-depreciation labels (`EBITDA`, `PBDIT`, `"before depreciation"`), and prevents *Adjusted EBIT* from duplicating unadjusted *EBITDA*.
3. **Context-Aware `EBIT Margin` vs. `EBITDA Margin` Guard:** Rejects `EBIT Margin` when sourced from explicitly pre-depreciation verbatim text; when identical margin percentages collide across both buckets, inspects depreciation/EBITDA context and underlying disclosed profit subtotals to preserve the true margin (`EBITDA Margin` vs. `EBIT Margin`) instead of blindly dropping one side.
4. **`Adjusted EBITDA` Duplicate Keyword Firewall:** Rejects *Adjusted EBITDA* equal to unadjusted *EBITDA* unless explicit adjustment keywords exist in the verbatim source text.
5. **Consolidated CARO Clause (xvii) Exclusion Firewall:** Automatically blocks Standalone CARO Clause (xvii) cash-loss certifications from leaking into Consolidated disclosures.

---

## 6. The Intelligence Engine: Metric Metadata Dictionary

All 37 target metrics are governed by a centralized Metric Metadata Dictionary injected across Layers 1 and 2:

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
| **2-Layer Fixed Hybrid + 5 Firewalls (Stress Test)** | 4 hardest multi-hundred-page filings (*Wipro FY23*, *APL Apollo FY18*, *3M India FY22*, *Adani Ent FY18*) | Presence-Matrix / Strict Numeric Precision | **100.0% (20/20)** presence / **95.0% (19/20)** numeric |
| **`gemini-decision-1` Direct Verification Audit** | All direct Decisions API accepts across 5 stress-test PDFs | Direct Accept Precision | **100.0% (7/7, 0 FPs)** |
| **Rare Sector-Metric Validation** | *ABB FY18* (`Bookings`), *Easy Trip FY22* (`Adjusted Revenue`, `Bookings`), *Wipro FY23* (`CC Growth`) | Rare Metric Capture Rate | **100.0%** on target rare metrics |
| **Large-PDF Cloud Slicing Test** | 721-page Annual Report (*Adani Ports FY23*) | Pre-escalation Agreement | **97.3% (72/74)**, 0 local chunking |

---

## 8. Conclusion

By unifying exhaustive 37-metric native multimodal harvesting (`gemini-3.1-flash-lite`), calibrated probability verification (`gemini-decision-1`) with confidence-gated escalation (`P < 0.85`), server-side cloud page slicing, a structured 37-metric Metadata Dictionary, and five deterministic Python accounting firewalls, the finalized **Two-Layer Hybrid Architecture** eliminates pre-screening recall risk while delivering **98.71%** baseline verified accuracy and **100.0%** presence-matrix precision on stress-test filings with full page-level provenance.
