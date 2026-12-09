# Commercial Proposal & Agreement: AI-Powered Financial Forensic Extraction

## 1. Project Overview & Scope

This agreement outlines the technical and commercial terms for the automated forensic extraction of **37 high-precision financial metrics** from historical corporate Annual Reports. Our proprietary two-layer hybrid multimodal AI architecture accurately extracts and isolates both **Consolidated** and **Standalone** metrics, replacing hundreds of hours of manual accounting audits with high-accuracy, fully traceable data pipelines.

The Total Project Scope is defined by the following parameters:

- **Target Universe:** 364 Companies
- **Historical Range:** 14 Years (2013–2026) per company
- **Total Document Volume:** **4,412 Annual Report PDFs** (4,061 reports across 2013–2025 + 351 reports for FY2026)

---

## 2. Deliverables & Data Hierarchy

All processed data will be delivered continuously to the shared Google Drive. Deliverables are structured into a three-tier hierarchy to ensure maximum auditability and ease of use:

### Tier 1: Per-PDF Extraction Workbooks
For every Annual Report processed, a dedicated `_POC3.xlsx` workbook is saved alongside the source PDF containing:
- One sheet dedicated to **Consolidated Disclosures** and metrics.
- One sheet dedicated to **Standalone Disclosures** and metrics.
- Full candidate audit log, physical page numbers, and verbatim source snippets for forensic verification.

### Tier 2: Per-Company Megasheets
For each company, a collated Megasheet workbook (`<Company>_Megasheet.xlsx`) aggregates the complete 2013–2026 historical data for that entity, structured identically with dedicated Consolidated and Standalone sheets.

### Tier 3: Final Global Master Sheets
Upon completion of each batch, all processed company datasets are seamlessly merged into two definitive global master workbooks in the root Drive folder:
- `final_extractions_consolidated.xlsx`
- `final_extractions_standalone.xlsx`

---

## 3. Project Phasing & Timeline

To ensure strict data quality and manageable delivery cycles, the project is executed in two phases. Global Master Sheets are continuously updated so Phase 2 merges seamlessly into Phase 1 deliverables:

- **Phase 1: Initial Validation & Batch Delivery**
  - **Scope:** First 150 Target Companies (2013–2026, ~1,834 PDFs)
  - **Estimated Timeline:** **6–8 business days** (including automated Megasheet compilation and QA verification)
- **Phase 2: Full-Scale Expansion**
  - **Scope:** Remaining 214 Target Companies (2013–2026, ~2,578 PDFs)
  - **Estimated Timeline:** **8–10 business days** (executed upon successful delivery and sign-off of Phase 1)

---

## 4. Transparent Tiered Pricing & Cost Estimation

Following recent architectural optimizations (introducing calibrated hybrid verification and deterministic accounting firewalls), we have reduced per-document extraction rates for Small and Medium reports by **₹5 per PDF** while maintaining >95% verified forensic accuracy.

Pricing is structured transparently by document page bracket:

| Document Size Bracket | Page Range | Total PDFs (2013–2026) | Rate per PDF | Estimated Subtotal (INR) |
| :--- | :--- | ---: | ---: | ---: |
| **Small** | 1 – 200 pages | 1,766 | **₹25** | **₹44,150** |
| **Medium** | 201 – 400 pages | 2,320 | **₹45** | **₹1,04,400** |
| **Large** | > 400 pages | 326 | **₹75** | **₹24,450** |
| **Total Extraction (4,412 PDFs)** | — | **4,412** | **~₹39.21 avg** *(~₹475 / company)* | **₹1,73,000** |

### Commercial Summary
- **Estimated Total Extraction Cost (4,412 PDFs):** **₹1,73,000**
- **Total Development & Pipeline Engineering Cost:** **₹1,00,000**
- **Estimated Combined Project Total:** **₹2,73,000** *(all cloud processing and storage overhead included)*

---

## 5. Payment Terms & Billing Policy

All totals in Section 4 (**₹1,73,000** extraction / **₹2,73,000** combined) are estimates based on the current **4,412 Annual Report PDFs** in the shared Drive folder. Final phase invoices are calculated strictly from the exact count of successfully processed PDFs in each page bracket (**₹25 / ₹45 / ₹75**) as recorded in `progress_log.json`. All cloud processing and storage costs are included.

- **Scope Adjustments:** Any newly added companies, fiscal years, or replacement PDFs beyond the current 4,412 documents will be billed at the same agreed bracket rates (**₹25 / ₹45 / ₹75**).
- **Unreadable / Corrupt PDFs:** Password-protected or corrupted PDFs that cannot be decoded are flagged in the audit log and **excluded from billing** unless a clean replacement file is provided.
- **Phase 1 Payment:** Upon delivery of the 150-company dataset (~1,834 PDFs), payment of the actual Phase 1 extraction cost (~₹71,900 est.) plus **50% of the development charge (₹50,000)** is due within **7 business days** of invoicing. Phase 2 processing commences upon receipt of Phase 1 payment.
- **Phase 2 Payment:** Upon completion of the remaining 214 companies (~2,578 PDFs), the final invoice will include the remaining **50% of the development charge (₹50,000)** plus the actual Phase 2 extraction cost (~₹1,01,100 est.), payable within **7 business days** of invoicing.

---

## 6. Commercial Terms, Acceptance & Data Governance

- **Acceptance Window:** Upon delivery of each phase's datasets, the Client has **5 business days** to review and flag any material technical discrepancies. If no issues are raised within this window, the phase delivery is deemed accepted for invoicing.
- **Scope Boundary:** This agreement covers the extraction of the **37 agreed target financial metrics** across Consolidated and Standalone scopes. Requests for additional metrics beyond the 37 targets or custom post-acceptance re-runs will be scoped and quoted separately.
- **Intellectual Property & Ownership:** Upon receipt of full payment for each phase, the Client receives **100% ownership** of all delivered Excel workbooks, JSON audit trails, Megasheets, and Global Master Sheets (including full Google Drive file ownership transfer). The Service Provider retains exclusive ownership of the underlying extraction codebase, prompt engineering framework, and pipeline architecture.
- **Data Confidentiality & Cloud Cleanup:** All source Annual Reports are processed via the Google Gemini API solely for financial metric extraction. Temporary cloud uploads and context caches are automatically deleted immediately upon completion of each PDF.

---

## 7. Agreement & Sign-Off

By signing below (or confirming approval in writing via email referencing this document), both parties agree to the scope, deliverables, tiered pricing, and terms outlined in this Commercial Proposal & Agreement.

### Service Provider

**Name:** Nitish Pal

**Email:** nitishpal2013@gmail.com

**Signature:** \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_

**Date:** \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_

---

### Client

**Name:** \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_

**Organization / Title:** \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_

**Email:** \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_

**Signature:** \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_

**Date:** \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_
