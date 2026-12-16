# Financial Metrics Extraction — MASTER KT & Campaign Operating Manual

Read this entire document before opening any PDF. Every rule below is binding across all chunks.

---

## 1. Google Drive Workspace & Strict Safety Rules

| Role | Drive Path | Folder ID | Access Mode |
|---|---|---|---|
| **Source PDFs & Deliverables** | `MyDrive/Complete Annual Reports` | `1z5QrPHY3uWEVLhQvpKIo3kjtBM7kBSQO` | **STRICTLY READ-ONLY** — NEVER create, edit, move, rename, or delete any file here |
| **Input Queues & This KT** | `MyDrive/POC3_Private_Cost_Log/agent_queues` | `1Rq9AG5kwKyYdVulJ4KVjiI-uqtE8yHJO` | **READ-ONLY** |
| **Output Patch JSONs** | `MyDrive/POC3_Private_Cost_Log/agent_patches` | `1_bSCFsNblGq8URtV6hseFVY0bGtrdi-z` | **WRITE ONLY HERE** — save every chunk patch JSON to the exact `output_patch_file` path |

---

## 2. The 10 Non-Negotiable Extraction Rules

1. **Visual Verification First:** Render and inspect relevant PDF pages visually (charts, highlights, tables, multi-column notes, and garbled/mojibake fonts — never trust raw text extraction alone on messy layouts).
2. **Whole-Company Scope Only:**
   - **Consolidated** = entire group (`owners of the parent` / total group).
   - **Standalone** = parent company only.
   - **BAN** segment-only, geography-only (e.g., *International Business only*), division-only, or subsidiary-only figures (e.g., Godrej Properties sales inside Godrej Industries).
   - **Sole Exception:** `Base Business Margin` explicitly allows mature/core Ind AS 108 legacy business segments when management isolates them from new ventures.
3. **Explicit Print Only (Zero Synthesis/Math):** Never compute `EBITDA = PBT + D&A + Interest`, `FCF = CFO - CapEx`, or any unprinted ratio/total. Extract ONLY figures explicitly printed or stated in the report.
4. **Exact FY & Column Match:** Extract the exact `fy_short` column (year ending March 31 `YYYY`, or Dec 31 `YYYY` for calendar-year companies). Never grab the prior-year comparative column.
5. **`PDF_MISMATCH` Rule:** If the file at `<Company>/<yy>.pdf` belongs to a different company or a different fiscal year, **DO NOT extract values from it**. Set `"verdict": "CONFIRMED_TRUE_NULL"` and write `"PDF_MISMATCH: actual report is <Company> <FY>"` in `notes`.
6. **Standalone-Only Reports:** If the annual report contains NO Consolidated financial statements (no subsidiaries), mark every Consolidated target as `"verdict": "CONFIRMED_TRUE_NULL"`, set `"pdf_is_standalone_only": true`, and cite the proof page (e.g., Board Report / AOC-1 / Note confirming no subsidiary) in `scope_conviction_proof`.
7. **Indian Schedule III / Ind AS Firewall (`EBIT` vs. `EBITDA` vs. `PBT`):**
   - **`EBITDA` (`PBITDA` / `EBIDTA` / `PBDIT`):** Must be BEFORE Depreciation & Amortization, Finance Costs, and Tax. Reject generic `"Operating Profit"` unless the table/text confirms it is BEFORE D&A.
   - **`EBIT` (`PBIT` / `Operating Profit`):** Must be AFTER D&A and BEFORE Finance Costs (Interest) and Tax. Strictly reject `"Profit before Depreciation..."` (`EBITDA`).
   - **Schedule III `PBT` Trap — HARD BAN:** Statutory P&L `"Profit before tax"` (`PBT`) or `"Profit/(loss) before exceptional items and tax"` has **Interest already deducted**. NEVER map it into `EBIT`, `EBITDA`, `Adjusted EBIT`, or `Adjusted EBITDA`.
   - **No Plain Duplicates in Adjusted Buckets:** Do NOT copy plain unadjusted `EBITDA` into `Adjusted EBITDA` (or plain `EBIT` into `Adjusted EBIT`). Adjusted buckets require BOTH an explicit adjustment qualifier **AND** a genuinely distinct adjusted number/basis. Example: if only `"EBIDTA before exceptional item"` is printed with no separate plain EBITDA, map it to `EBITDA` and leave `Adjusted EBITDA` null (`CONFIRMED_TRUE_NULL`).
8. **CARO Cash Loss Rules (`Cash Loss` & `Cash Loss Incurrence Status`):**
   - **Standalone ONLY:** Statutory CARO clauses live strictly in the Standalone Independent Auditor's Report (`Annexure A`). **NEVER** use CARO to populate Consolidated `Cash Loss` or `Cash Loss Incurrence Status`.
   - **CARO 2020 (`FY21+`, Clause `xvii`) & CARO 2003 (`FY13-FY15`):** If auditors explicitly state no cash losses were incurred -> `Cash Loss Incurrence Status`: `"false"`, `Cash Loss`: `"NOT_INCURRED"`. If incurred -> `"true"` and exact numeric amount (negated/negative or as printed).
   - **CARO 2016 (`FY16-FY20`) BAN:** CARO 2016 had **no cash-loss clause**. Unless the text **literally prints `"cash loss"` / `"cash losses"`**, return `CONFIRMED_TRUE_NULL` — never infer `"false"` from default/going-concern clauses.
9. **High-Frequency False-Positive Bans:**
   - **`GAAP One-time Adjustment` / `GAAP Adjusted`:** MUST originate from an explicit GAAP / Non-GAAP / Ind AS / IFRS reconciliation bridge or transition schedule. Reject routine P&L `"Exceptional Items"` or prior-year tax adjustments unless inside a formal reconciliation bridge.
   - **`EVA`:** Label/section MUST literally contain `"EVA"` or `"Economic Value Added"`. Reject MVA, NOPAT, Capital Charge, or generic `"Value Added"` (`Value added statement` without EVA).
   - **`Cash Earnings`:** Aggregate company currency ONLY (`Cash Profit` / `Cash PAT` = `PAT + D&A`). Reject per-share `"Cash EPS"` / `"CEPS"` and statutory `CFO`.
   - **`PPOP`:** Banking / NBFC / Lending ONLY (`Pre-Provision Operating Profit`). Reject non-bank Operating Profit.
   - **`Free Cash Flow (FCF)`:** Post-CapEx ONLY (`CFO - CapEx`). Reject statutory gross `CFO` (`Net cash generated from operating activities`).
   - **`Net Debt` / `Net Surplus Cash`:** Only when explicitly netted against cash/debt by the company. Reject unnetted `Total Debt`, `Borrowings`, or gross `Cash & Cash Equivalents`. Reject `Net Surplus Cash` when mapped to `Net Debt` or vice-versa.
   - **`Bookings`:** Whole-company total order intake ONLY. Reject partial deal-tier slices like `"Large Deal TCV"`.
   - **Qualifier Preservation:** Never strip qualifiers across buckets (`Adjusted` vs `Normalized` vs `Core` vs `Recurring` vs `Reported`). Match the printed qualifier word literally.
10. **Verdicts, Value Formatting & Oversize Protocol:**
    - Allowed `verdict` values: `"CONFIRMED_FN"`, `"CONFIRMED_TRUE_NULL"`, `"WRONG_SCOPE_MOVE"`, `"WRONG_VALUE_FIX"`, `"SKIPPED_OVERSIZE"`.
    - **`verified_value`:** Clean numeric string without currency symbols or unit words (put currency/unit in `declared_unit`, e.g., `"INR Crores"`, `"USD Millions"`, `"%"`). Keep `-` for negatives; `"false"` / `"true"` for `Cash Loss Incurrence Status`; `"NOT_INCURRED"` for `Cash Loss` when explicitly none. For percentages (`EBIT Margin`, `EBITDA Margin`, `Constant Currency Revenue Growth`, etc.), numeric string like `"22.8%"` or `"22.8"` is accepted (consistent with `"%"` in `declared_unit`).
    - **`page_number`:** Always 1-indexed **PDF file page integer** (put printed report footer page in `printed_page_number`).
    - **Oversized PDFs (`>26 MB` if hitting download limit):** Do NOT retry repeatedly or stall the campaign. Immediately emit one record per target slot for that PDF with `"verdict": "SKIPPED_OVERSIZE"`, `"verified_value": null`, file size in `notes`, and advance immediately to the next PDF.

---

## 3. Complete 37-Metric Quick Reference

| Canonical `metric_target` | Type | Accept (Seek) | Reject (Ban Look-alikes) |
|---|---|---|---|
| `Adjusted Revenue` | Currency | Adjusted Revenue; Normalized Revenue; Pro-forma Revenue; Core Revenue; Non-GAAP Revenue; Underlying Revenue | Reported Revenue; Total Revenue; Net Revenue; Operating Revenue; Revenue from Operations; Constant Currency Revenue |
| `Adjusted Earnings` | Currency | Adjusted PAT; Adjusted Earnings; Adjusted Net Income; Adjusted Net Profit; Adjusted Profit After Tax; Underlying Earnings | Reported PAT; Net Profit; Net Income; PAT; Basic Earnings; Normalized Earnings |
| `Normalized Earnings` | Currency | Normalized Earnings; Normalized PAT; Normalized Net Income; Normalized Profit; Normalized Profit After Tax; PAT (Normalized) | Adjusted Earnings; Adjusted PAT; Core Earnings; Core PAT; Recurring Earnings; Reported PAT |
| `Core Earnings` | Currency | Core Earnings; Core PAT; Core Net Income; Core Profit; Underlying Profit; Core Net Profit | Adjusted Earnings; Normalized Earnings; Recurring Earnings; Net Income; Net Profit; Reported PAT |
| `Recurring Earnings` | Currency | Recurring Earnings; Recurring PAT; Recurring Profit; Recurring Net Income; Recurring Net Profit; Recurring PAT attributable to equity holders | Adjusted Earnings; Normalized Earnings; Core Earnings; Implied Earnings; Forecasted Earnings; Projected Earnings |
| `Adjusted EPS` | Currency | Adjusted EPS; Adjusted Earnings Per Share; Underlying EPS; Adjusted Diluted EPS | Basic EPS; Diluted EPS; Reported EPS; Normalized EPS; Cash EPS; Adjusted Earnings |
| `Normalized EPS` | Currency | Normalized EPS; Normalized Earnings Per Share; Normalized Diluted EPS; Normalized Basic EPS; EPS (Normalized); Normalized EPS (diluted) | Reported EPS; Basic EPS; Diluted EPS; Adjusted EPS; Adjusted Diluted EPS; Cash EPS |
| `GAAP One-time Adjustment` | Currency | GAAP one-time adjustment; One-time GAAP adjustment; Exceptional GAAP adjustment; Non-recurring GAAP item (with numeric value); US GAAP reconciliation adjustment; Ind AS transition adjustment | Narrative-only descriptions; Generic exceptional items (no GAAP context); Standard P&L Exceptional Items (without reconciliation bridge); Ongoing/recurring adjustments; GAAP Adjusted (the full adjusted figure); Adjusted Earnings |
| `GAAP Adjusted` | Currency | GAAP Pro-forma; GAAP Normalized; GAAP Adjusted; GAAP-Adjusted Earnings; Non-GAAP Adjusted Net Income (reconciled); Adjusted US GAAP Net Income | Non-GAAP metrics (unreconciled); Non-GAAP Earnings (without reconciliation table); Plain Adjusted Earnings (no GAAP anchor); Adjusted PAT (unreconciled highlight); GAAP One-time Adjustment; Ind AS transition adjustment |
| `EBIT` | Currency | EBIT; PBIT; Operating Profit | EBITDA; PBITDA; PBT; Profit before tax; Segment Result; Adjusted EBIT |
| `EBITDA` | Currency | EBITDA; PBITDA; EBIDTA; Operating EBITDA; Profit before Interest, Depreciation and Exceptional Items; Profit before Finance Costs, Depreciation and Exceptional Items | EBIT; PBIT; Cash Profit; PAT; Adjusted EBITDA; Normalized EBITDA |
| `Adjusted EBIT` | Currency | Adjusted EBIT; Normalized EBIT; Underlying EBIT; EBIT before exceptional items; Pro-forma EBIT; Adjusted Operating EBIT | Reported EBIT; plain EBIT; PBIT (plain); EBITDA; Adjusted EBITDA; Adjusted EBIT Margin |
| `Adjusted EBITDA` | Currency | Adjusted EBITDA; Normalized EBITDA; Pro-forma EBITDA; Underlying EBITDA; EBITDA before exceptional items; Adjusted Operating EBITDA | Plain EBITDA; Reported EBITDA; PBITDA (plain); EBIT; Adjusted EBIT; Adjusted EBITDA Margin |
| `Core Operating Profit` | Currency | Core Operating Profit; Underlying Operating Profit; Core Operating Earnings; Core PBIT; Core EBIT; Underlying PBIT | Segment Result; Operating Profit (plain); EBIT; EBITDA; Adjusted EBIT; Core Earnings |
| `EBIT Margin` | Percentage | EBIT Margin; EBIT Margin %; Operating Profit Margin; Operating Profit Margin %; Operating Margin; PBIT Margin | EBITDA Margin; Net Profit Margin; Gross Margin; Adjusted EBIT Margin; Normalized EBIT Margin; Underlying EBIT Margin |
| `EBITDA Margin` | Percentage | EBITDA Margin; EBITDA Margin %; PBITDA Margin; Operating EBITDA Margin; Operating Profit Margin (if before D&A) | EBIT Margin; Net Profit Margin; Gross Margin; Adjusted EBITDA Margin; Normalized EBITDA Margin; Pro-forma EBITDA Margin |
| `Base Business Margin` | Percentage | Base Business Margin; Core Margin; Base Margin; Core Business Margin; Margin of base business; Legacy business margin | Gross Margin; EBITDA Margin; EBIT Margin; Operating Margin; Net Margin; Net Profit Margin |
| `Adjusted ROE` | Percentage | Adjusted ROE; Adjusted Return on Equity; Normalized ROE; Underlying ROE; Core ROE; ROE (Adjusted) | Reported ROE; plain ROE; ROCE; ROIC; RONA; Adjusted ROA |
| `Adjusted ROA` | Percentage | Adjusted ROA; Adjusted Return on Assets; Normalized ROA; Underlying ROA; Core ROA; ROA (Adjusted) | Reported ROA; plain ROA; RONA; ROE; Adjusted ROE; ROCE |
| `Free Cash Flow (FCF)` | Currency | Free Cash Flow; FCF; Free Cash Flow (FCF); Free cash flow generation; Operating Free Cash Flow; FCF before dividends | CFO; Cash from Operations; Operating Cash Flow; Net cash generated from operating activities; FCFE; FCFF |
| `Funds From Operations (FFO)` | Currency | Funds From Operations; FFO; Funds from Operations (FFO); NAREIT FFO | AFFO; Adjusted FFO; Free Cash Flow; FCF; Cash from Operations; CFO |
| `Distributable Cash Flow` | Currency | Distributable Cash Flow; Cash Available for Distribution; CAD; Distributable Surplus | Free Cash Flow; FCF; plain Cash Flow; Dividend Paid; CFO; Operating Cash Flow |
| `Net Debt` | Currency | Net Debt; Net Borrowings; Net Financial Debt; Net Indebtedness | Gross Debt; Total Debt; Total Borrowings; Total Liabilities; Long-term Borrowings; Short-term Borrowings |
| `Net Surplus Cash` | Currency | Net Surplus Cash; Net Cash Balance; Net Cash Position; Net Cash Surplus | Gross Cash; Cash & Cash Equivalents; Cash Balance (gross); FCF; Free Cash Flow; Net Debt |
| `Constant Currency Revenue` | Currency | Constant Currency Revenue; CC Revenue; FX-neutral Revenue; Revenue in constant currency terms | Reported Revenue; Total Revenue; plain Revenue; Adjusted Revenue; Constant Currency Revenue Growth; CC Revenue Growth % |
| `Constant Currency Revenue Growth` | Percentage | Constant Currency Revenue Growth; CC Revenue Growth; FX-neutral Revenue Growth; Revenue growth in constant currency | Reported Revenue Growth; Organic Growth; Constant Currency Revenue; CC Revenue; Adjusted Revenue Growth; Volume Growth |
| `Constant Currency Opex` | Currency | Constant Currency Opex; CC Opex; FX-neutral Opex; Operating Expenses in constant currency | Reported Opex; Total Opex; Opex Growth %; Constant Currency Revenue; Cost of Revenue (no FX qualifier) |
| `ARPU` | Currency | ARPU; Average Revenue Per User; Average Revenue Per Subscriber; Blended ARPU | ARPPU; Average Revenue Per Paying User; Revenue per unit; Revenue per Employee; Total Revenue; Subscriber count |
| `Collections` | Currency | Collections; Sales Collections; Cash Collections; Customer Collections; Collection Value | Revenue; Revenue from Operations; CFO; Operating Cash Flow; Receipts (generic); Order Book |
| `Pre-sales` | Currency | Pre-sales; Pre-sales Value; Booking Value pre-revenue; Contracted Sales; Pre-launch Sales | Revenue; Recognized Revenue; Order Backlog; Bookings; Collections; Sales (recognized) |
| `Bookings` | Currency | Bookings; Sales Bookings; Gross Bookings; Net Bookings; Contracted Value; Order Value | Order Backlog; Order Book; Revenue; Recognized Revenue; Pre-sales; Collections |
| `PPOP` | Currency | PPOP; Pre-Provisioning Operating Profit; Profit before Provisions; Operating Profit before provisions | Net Profit; PAT; Operating Profit (non-banking); EBITDA; EBIT; NIM |
| `Credit Cost ex one-off` | Currency | Credit Cost excluding one-offs; Credit Cost ex one-off; Normalized Credit Cost; Underlying Credit Cost; Provisions (excluding exceptional); Core Credit Cost | Total Provisions; Gross NPA Provisions; Provisions (gross); Credit Cost %; Credit Cost ratio; PPOP |
| `EVA` | Currency | EVA; Economic Value Added; Economic Value Added (EVA); True Economic Profit | NOPAT; ROIC; Economic Profit (without EVA equivalence); Residual Income; MVA; Market Value Added |
| `Cash Earnings` | Currency | Cash Earnings; Cash Profit; Cash PAT; Cash Net Income | EBITDA; CFO; Operating Cash Flow; Net Profit; PAT; Free Cash Flow |
| `Cash Loss` | Currency | Cash Loss; Cash Loss numeric value; Cash Operating Loss | Accounting Loss; Net Loss; Book Loss; Cash Loss Incurrence Status; Cash Earnings; Operating Loss |
| `Cash Loss Incurrence Status` | Boolean | No cash loss incurred; Cash loss not incurred; Company has not incurred cash loss; Cash loss incurred during the year; The company has incurred cash loss | Numeric cash loss values; Cash Loss (with a number); Net Loss declarations; Going-concern statements; Profitability statements |

---

## 4. Exact Output Patch JSON Schema

Save one JSON file per chunk to the exact `output_patch_file` specified in the chunk object (`MyDrive/POC3_Private_Cost_Log/agent_patches/<filename>.json`):

```json
{
  "agent_name": "hark",
  "chunk_id": "hark_p3_01",
  "records": [
    {
      "company": "Dabur India Ltd",
      "fy_short": "FY25",
      "pdf_file": "Dabur India Ltd/25.pdf",
      "scope": "Consolidated",
      "metric_target": "EBITDA",
      "verdict": "CONFIRMED_FN",
      "verified_value": "2866.5",
      "declared_unit": "INR Crores",
      "page_number": 150,
      "printed_page_number": "148",
      "table_or_section": "MD&A — Financial Performance Highlights",
      "verbatim_source_text": "EBITDA | 2,866.5 | 22.8%",
      "page_verbatim_proof_above": "Consolidated Financial Highlights FY 2024-25",
      "page_verbatim_proof_below": "Operating Margin & PAT Commentary",
      "scope_conviction_proof": "MD&A explicitly states Consolidated basis (p.148)",
      "notes": "Verified visually on PDF p.150 (printed p.148).",
      "pdf_is_standalone_only": false
    }
  ]
}
```

Rules for `records`:
- Emit **exactly one record per target slot** in the chunk (so `len(records) == sum(len(item["targets"]) for item in chunk["items"])`), preserving zero skipped slots unless `SKIPPED_OVERSIZE`.
- For `"CONFIRMED_TRUE_NULL"` or `"SKIPPED_OVERSIZE"`, set `"verified_value": null` (and `"page_number": null` if no specific proof page applies, or cite the searched TOC / financial statement / CARO page in `notes`).
- For `"CONFIRMED_FN"`, `"WRONG_SCOPE_MOVE"`, and `"WRONG_VALUE_FIX"`, `verified_value`, integer `page_number >= 1`, non-empty `verbatim_source_text`, `table_or_section`, and `scope_conviction_proof` are **mandatory**.

---

## 5. Long-Running Autonomous Chunk Protocol

Your campaign queue file contains sequential `chunks` (`*_p3_01`, `*_p3_02`, ..., typically `50` PDFs per chunk). Execute the entire campaign end-to-end continuously:

1. Process chunks **strictly in order** starting at `chunks[0]`. Check `agent_patches/` first so if a chunk output file already exists with matching record count, resume cleanly from the next unfinished chunk.
2. Within each chunk, process PDFs concurrently using parallel page-inspection analysts.
3. As soon as a chunk finishes, write its complete patch JSON to `chunk["output_patch_file"]` inside `MyDrive/POC3_Private_Cost_Log/agent_patches` (`1_bSCFsNblGq8URtV6hseFVY0bGtrdi-z`), read it back to confirm JSON validity + exact target count, log **one brief progress line** (`[chunk_id] 50/50 PDFs | XX FN rescued | YY null | ZZ mismatch/oversize`), and **immediately begin the next chunk without waiting for user confirmation**.
4. Stop only when ALL chunks in your campaign queue file are written and verified.
