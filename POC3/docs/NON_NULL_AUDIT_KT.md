# Phase 1 Full Non-Null Verification & Correction — Instinct Operating KT

Read this entire document AND `MASTER_KT.md` before opening any PDF. Every rule below is binding across all `non_null_XX.json` batches.

---

## 1. Google Drive Workspace & Strict Safety Rules

| Role | Drive Path | Access Mode |
|---|---|---|
| **Source PDFs** | `MyDrive/Complete Annual Reports` (`1z5QrPHY3uWEVLhQvpKIo3kjtBM7kBSQO`) | **STRICTLY READ-ONLY** — NEVER create, edit, move, rename, or delete any file here |
| **Input Queues & KT** | `MyDrive/POC3_Private_Cost_Log/non_null_queues` | **READ-ONLY** — read `non_null_XX.json`, `NON_NULL_AUDIT_KT.md`, and `MASTER_KT.md` |
| **Oversize Split Parts** | `oversize_parts_folder` path listed in queue item (`agent_queues/oversize_splits` or `oversize_splits`) | **READ-ONLY** — use sequential `<22 MB` part PDFs whenever a PDF exceeds 25.5 MB |
| **Output Patch JSONs** | `MyDrive/POC3_Private_Cost_Log/non_null_patches` | **WRITE ONLY HERE** — save every batch to the exact `output_patch_file` (`instinct_nn_XX.json`) |

---

## 2. Audit Protocol (Per PDF)

1. **Step 1 — Scope Gate (Standalone-Only vs. Dual-Scope Check):**
   - Before trusting any `Consolidated` number, inspect the Table of Contents, Independent Auditor's Report, Board's/Directors' Report, or Corporate/Subsidiary Notes (`AOC-1` / Note on Subsidiaries) to confirm whether the company actually has subsidiaries and **Consolidated Financial Statements** in that FY PDF.
   - If the report has **NO subsidiaries and NO Consolidated Financial Statements**:
     - Set `"pdf_is_standalone_only": true` on **every record** emitted for that PDF.
     - **CRITICAL BAN:** On a standalone-only PDF, **NO `Consolidated` slot may ever be `CONFIRMED_CORRECT`**. Every `Consolidated` slot MUST become either:
       - **`WRONG_SCOPE_MOVE`** (`"scope": "Consolidated"`, `"target_scope": "Standalone"`), if the value is a valid Standalone figure and `opposite_scope_value` (`Standalone`) is `null`; OR
       - **`CONFIRMED_FALSE_POSITIVE`**, if `Standalone` already holds the valid figure (`opposite_scope_value` is populated) or if the extracted figure itself is invalid.

2. **Step 2 — Verify Every Queued Non-Null Slot (`current_value` @ `current_page`):**
   - Render and visually inspect `current_page` (plus neighboring pages / financial statements / Highlights / Notes as needed).
   - Verify all 10 extraction & accounting rules from `MASTER_KT.md`:
     - Exact PDF (`company`, `fy_short`) — if wrong company/year, emit `PDF_MISMATCH: actual report is <Company> <FY>` in `notes`.
     - Exact current FY column (`fy_short`) — reject prior-year comparative numbers.
     - Explicit print only — reject derived sums (`PBT + D&A + Interest`) or hallucinated ratios.
     - Whole-company scope only — reject segment-only, geography-only (`International Business`), or subsidiary-only numbers inside `Consolidated` (exception: `Base Business Margin`).
     - Schedule III / Ind AS firewall: reject statutory `PBT` in `EBIT`/`EBITDA`/`Adjusted EBIT`/`Adjusted EBITDA`; reject EBIT-level `Operating Profit` in `EBITDA`; reject plain duplicates in `Adjusted` / `Normalized` / `Core` / `Recurring` buckets.
     - High-frequency FP bans: CARO applies strictly to `Standalone` (never `Consolidated`); CARO 2016 (`FY16–FY20`) has NO cash-loss clause unless `"cash loss"` is literally printed; reject `Cash EPS` in `Cash Earnings`; reject non-bank `Operating Profit` in `PPOP`; reject routine P&L tax/exceptional lines in `GAAP One-time Adjustment`; reject unnetted total debt/cash in `Net Debt`/`Net Surplus Cash`; reject generic `Value Added` lacking explicit `EVA`/`Economic Value Added`.
   - If `current_value` is **slightly wrong** (wrong FY column, wrong sign/parentheses, rounding truncation, `EBITDA <-> EBIT` scale mix-up, wrong unit/page, or a better audited number exists in that scope), issue **`WRONG_VALUE_FIX`** with the corrected `verified_value`, `declared_unit`, `page_number`, `printed_page_number`, `table_or_section`, `verbatim_source_text`, `scope_conviction_proof`, and `notes`.

3. **Step 3 — Exact 1-to-1 Output Schema:**
   - Emit **exact same number of records** (`len(records) == total_slots`) in `output_patch_file` (`non_null_patches/instinct_nn_XX.json`) matching every queued `(company, fy_short, scope, metric_target)` in `non_null_XX.json`.
   - Use **ONLY** these allowed `verdict` values:
     - `"CONFIRMED_CORRECT"`
     - `"CONFIRMED_FALSE_POSITIVE"`
     - `"WRONG_VALUE_FIX"`
     - `"WRONG_SCOPE_MOVE"`
     - `"SKIPPED_OVERSIZE"` *(only if even `split_files` cannot be read)*
   - For a wrong-company/wrong-year PDF, set `"verdict": "CONFIRMED_FALSE_POSITIVE"` and put `"PDF_MISMATCH: actual report is <Company> <FY>"` in `notes`.
   - **Rule on `page_number`:** Always 1-indexed integer **PDF file page** (put printed footer page string in `printed_page_number`). On split oversize PDFs (`oversize_parts_folder`), map back to original **1-indexed global PDF page** (`part.page_start + page_in_part - 1`).

---

## 3. Exact JSON Output Examples

```json
[
  {
    "company": "Campus Activewear Ltd",
    "fy_short": "FY25",
    "pdf_file": "Campus Activewear Ltd/25.pdf",
    "scope": "Standalone",
    "metric_target": "EBIT",
    "verdict": "CONFIRMED_CORRECT",
    "pdf_is_standalone_only": true
  },
  {
    "company": "Campus Activewear Ltd",
    "fy_short": "FY25",
    "pdf_file": "Campus Activewear Ltd/25.pdf",
    "scope": "Consolidated",
    "target_scope": "Standalone",
    "metric_target": "EBITDA",
    "verdict": "WRONG_SCOPE_MOVE",
    "verified_value": "258.22",
    "declared_unit": "Rs. in crores",
    "page_number": 46,
    "printed_page_number": "44",
    "table_or_section": "Board's Report - Financial Highlights",
    "verbatim_source_text": "EBITDA 258.22 215.34",
    "scope_conviction_proof": "Auditor's Report (p.135) and Note 49j (p.214) confirm the Company does not have any subsidiary; single standalone financial statements set.",
    "notes": "Campus FY25 is standalone-only. Moved Board's Report EBITDA 258.22 crore from Consolidated to blank Standalone.",
    "pdf_is_standalone_only": true
  },
  {
    "company": "Campus Activewear Ltd",
    "fy_short": "FY24",
    "pdf_file": "Campus Activewear Ltd/24.pdf",
    "scope": "Consolidated",
    "metric_target": "EBITDA Margin",
    "verdict": "CONFIRMED_FALSE_POSITIVE",
    "notes": "Campus FY24 has no consolidated financial statements (standalone-only per p.3 contents and p.39 Board's Report), and Standalone EBITDA Margin 14.87% is already populated.",
    "pdf_is_standalone_only": true
  },
  {
    "company": "Example Corp Ltd",
    "fy_short": "FY23",
    "pdf_file": "Example Corp Ltd/23.pdf",
    "scope": "Consolidated",
    "metric_target": "EBITDA",
    "verdict": "WRONG_VALUE_FIX",
    "verified_value": "1,420.50",
    "declared_unit": "INR Crores",
    "page_number": 52,
    "printed_page_number": "50",
    "table_or_section": "MD&A Consolidated Financial Overview",
    "verbatim_source_text": "Consolidated EBITDA 1,420.50 1,190.20",
    "scope_conviction_proof": "Section header states Consolidated Financial Highlights for FY 2022-23.",
    "notes": "Original extraction grabbed FY22 comparative column (1,190.20); fixed to FY23 current-year figure 1,420.50.",
    "pdf_is_standalone_only": false
  }
]
```
