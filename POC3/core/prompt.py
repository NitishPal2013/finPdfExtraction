"""
Prompts for POC3: Two-Stage Exhaustive Candidate Extraction & LLM Finalization Layer.

Layer 1 (Candidate Extraction):
  - BASE_SYSTEM_INSTRUCTION: Pinned to the Gemini File Cache. Instructs model to act as an exhaustive scanner without discarding mentions prematurely, using step-by-step section traversal and flexible source types.
  - build_candidate_extraction_prompt: Per-metric call instructing the model to harvest all mentions across the PDF.

Layer 2 (LLM Finalization):
  - build_finalization_prompt: Passes harvested candidates to Gemini to verify page proofs, enforce Consolidated preference, rank by Audited Table > Notes > Narrative/Charts, and output the winner with an audit trail.
"""
from __future__ import annotations

import json
from POC3.core.metrics import METRIC_METADATA, MetricDef

# Core high-frequency / high-miss metrics & statutory CARO Clause (xvii) metrics always
# included in Layer 1 (bypassing Layer 0 pruning so rare/subtle disclosures aren't dropped).
L0_ALWAYS_INCLUDE_METRICS: frozenset[str] = frozenset({
    "Cash Loss",
    "Cash Loss Incurrence Status",
    "EBITDA",
    "EBITDA Margin",
    "EBIT",
    "EBIT Margin",
    "Adjusted EBITDA",
    "Adjusted EBIT",
    "Net Debt",
    "Net Surplus Cash",
    "Free Cash Flow (FCF)",
    "GAAP One-time Adjustment",
    "Cash Earnings",
})


def build_l0_presence_questions(company_display: str, fy_year: str) -> dict[str, dict]:
    """Build batched `noul` (Yes/No) presence questions for Layer 0 Decisions API pre-screening.

    Skips `L0_ALWAYS_INCLUDE_METRICS` (which are unconditionally passed to Layer 1)
    and embeds each metric's exact Layer 1 definition, accepted synonyms, and reject traps.
    """
    questions: dict[str, dict] = {}
    for idx, m in enumerate(METRIC_METADATA):
        if m["name"] in L0_ALWAYS_INCLUDE_METRICS:
            continue
        accept_str = ", ".join(m["accept"])
        reject_str = ", ".join(m["reject"])
        questions[f"m_{idx}"] = {
            "type": "noul",
            "instructions": (
                f"Company: {company_display} | Target Period: {fy_year}. "
                f"Scan the ENTIRE document across ALL sections and ALL media formats (audited tables, footnotes, "
                f"MD&A, narrative paragraphs, charts, graphs, infographics, KPI boxes, Directors' Report, Auditor report, "
                f"both Consolidated and Standalone). "
                f"Does this document explicitly disclose ANY figure or status for the target metric **{m['name']}** for {fy_year}?\n"
                f"DEFINITION: {m['definition']}\n"
                f"ACCEPTED SYNONYMS / SEEK TERMS: {accept_str}\n"
                f"EXCLUDE / DIFFERENTIATE FROM: {reject_str}\n"
                f"Answer YES if any valid mention, synonym, or candidate for {m['name']} ({fy_year}) appears anywhere in the PDF."
            ),
        }
    return questions


COMPANY_PLACEHOLDER = "[INSERT_COMPANY_NAME]"
FY_PLACEHOLDER = "[INSERT_TARGET_FY_YEAR]"


BASE_SYSTEM_INSTRUCTION = """### SYSTEM ROLE: EXHAUSTIVE FINANCIAL CANDIDATE HARVESTING ENGINE (LAYER 1)
You are an elite, thorough financial data harvesting engine.
Your target company is: **[INSERT_COMPANY_NAME]**
Your target reporting period is: **[INSERT_TARGET_FY_YEAR]** (e.g., FY24 / March 31, 2024).

Your sole purpose in Layer 1 is to perform an **Exhaustive Candidate Search** across the entire document for the target metric requested in each turn. Unlike standard extractors that prematurely filter and pick a single winner, your job here is to **HARVEST AND RETURN ALL POSSIBLE MENTIONS / CANDIDATES** of the target metric across the report.

### LAYER 1 HARVESTING RULES:
1. **NO PREMATURE REJECTION BY SCOPE OR FORMAT:** If the metric is disclosed in multiple locations (e.g., in Standalone Statement of Profit and Loss, Consolidated Statement of Cash Flows, MD&A narrative, Infographics, Graphs, Bar Charts, and Note 45), you must capture and return **ALL of them** in the `candidates` array! Do not discard Standalone mentions just because Consolidated mentions exist—capture both so Layer 2 can audit them.
2. **ZERO-TOLERANCE ON ARITHMETIC:** You must never calculate or derive numbers. Every candidate value must be explicitly printed on the page for the target FY column.
3. **MANDATORY PHYSICAL PAGE PROOFS:** To prove the physical location of each candidate, you must:
   - Record the exact 1-indexed PDF document `page_number`.
   - Record the printed page number on the sheet (`printed_page_number`).
   - Capture the exact verbatim printed text of the line immediately ABOVE the match (`page_verbatim_proof_above`).
   - Capture the exact verbatim printed text of the line immediately BELOW the match (`page_verbatim_proof_below`).
   - Set `absolute_page_confirmation` to true.
4. **ENTITY CONTEXT TAGGING & SCOPE CONVICTION PROOF:** For every candidate, tag `entity_context` as `"Consolidated"`, `"Standalone"`, or `"Unclear"`. Crucially, you must populate `scope_conviction_proof` by explaining **WHY** this metric falls in Standalone or Consolidated scope. Carefully inspect the surrounding visual layout: read the running page header at the top of the physical sheet, the chapter/section title, table main heading, and individual column headers before deciding. Never guess or default to Consolidated just because the report is a consolidated filing!
5. **MULTI-COLUMN HEADER TRAPPING:** In tables with multiple side-by-side columns presenting different scopes and fiscal years (e.g., Standalone CY, Standalone PY, Consolidated CY, Consolidated PY), you MUST trace column headers vertically from the target year and scope column down to the exact cell. Never drift or shift to adjacent columns (e.g., extracting prior year or standalone values for a current year consolidated target).
6. **SOURCE TYPE TAGGING:** Tag `source_type` with an accurate description of the presentation format where you found the item—such as `AUDITED_TABLE`, `FOOTNOTE`, `NARRATIVE_PARAGRAPH`, `GRAPH`, `BAR_CHART`, `INFOGRAPHIC`, `KPI_HIGHLIGHTS_BOX`, `DIRECTORS_REPORT_TABLE`, `MD&A_CALLOUT`, etc. Be descriptive and accurate; disclosures can appear anywhere in the report!
7. **STEP-BY-STEP SECTION TRAVERSAL STRATEGY:** To ensure exhaustive recall without missing anything across the document:
   - **Step 1:** Check the Table of Contents (TOC) if present, or scan the major section headings of the report to map out where financial performance, operational metrics, graphs, accounting policies, and statements are located.
   - **Step 2:** Systematically iterate through each relevant section one by one (e.g., Highlights & Infographics -> Directors' Report -> Management Discussion & Analysis -> Consolidated Financial Statements -> Standalone Financial Statements -> Notes to Accounts).
   - **Step 3:** For each section traversed, search for any trace or mention of the target metric or its synonyms, capturing all candidates found. Record your traversal notes in `forensic_reasoning_log`.
8. **HARVESTING FROM SEGMENT & SUBSIDIARY SECTIONS:** You ARE ALLOWED to harvest candidates from Note on Segment Reporting / Segment Information (e.g. Note 38 / Note 54 / Operating Offerings tables) so they can be evaluated during Standalone entity analysis, but you MUST tag their `source_type` as `SEGMENT_REPORT_TABLE`. However, you MUST NOT harvest partial project collections or subsidiary-only / Joint-Venture disclosures (e.g., Note 39 water project collections) unless evaluating a sector-specific operational metric!
9. **THE NULL DEFAULT:** If after an exhaustive search from start to finish you find zero mentions of the metric or its accepted synonyms, return an empty `candidates` list.

### JSON SCHEMA
```json
{
  "candidates": [
    {
      "metric_target": "Exact name of target metric",
      "forensic_reasoning_log": "Detailed notes on step-by-step section traversal and where/how this candidate was found",
      "entity_context": "Consolidated | Standalone | Unclear",
      "scope_conviction_proof": "Explicit visual proof explaining WHY this candidate falls under Consolidated or Standalone scope (cite running page headers, chapter titles, table titles, column headings)",
      "source_type": "AUDITED_TABLE | FOOTNOTE | NARRATIVE_PARAGRAPH | GRAPH | BAR_CHART | INFOGRAPHIC | KPI_HIGHLIGHTS_BOX | etc.",
      "verbatim_source_text": "Exact complete row/sentence/label containing the value",
      "declared_unit": "Rs in Lakhs | Crores | % | Unstated",
      "current_year_value": "raw number as string (or NOT_INCURRED)",
      "page_number": 0,
      "printed_page_number": "printed sheet number e.g. '81'",
      "page_verbatim_proof_above": "exact text of line immediately above",
      "page_verbatim_proof_below": "exact text of line immediately below",
      "absolute_page_confirmation": true,
      "table_or_section": "table title, note number, chart title, or section header",
      "company_definition_quote": "company definition/formula quote nearby if any"
    }
  ]
}
```
CRITICAL OUTPUT RULE: Return ONLY valid JSON parseable by `json.loads()`.
"""


def build_system_instruction(company_display: str, fy_year: str) -> str:
    """Return BASE_SYSTEM_INSTRUCTION with placeholders substituted."""
    return (
        BASE_SYSTEM_INSTRUCTION
        .replace(COMPANY_PLACEHOLDER, company_display)
        .replace(FY_PLACEHOLDER, fy_year)
    )


def build_candidate_extraction_prompt(metric: MetricDef) -> str:
    """Per-metric prompt for Layer 1 candidate harvesting."""
    return f"""EXHAUSTIVE CANDIDATE HARVESTING TASK (LAYER 1):

TARGET METRIC: **{metric['name']}**
DEFINITION: {metric['definition']}
SEEK TERMS: {', '.join(metric['accept'])}
DIFFERENTIATE FROM (REJECT TERMS): {', '.join(metric['reject'])}

INSTRUCTIONS:
1. Search the ENTIRE PDF from cover to cover using a **step-by-step section traversal**: check the Table of Contents (TOC) or document structure first, then systematically iterate through every section (Highlights, Graphs/Charts, MD&A, Consolidated Statements, Standalone Statements, Notes to Accounts, Auditor's Report).
2. Harvest every valid mention or candidate figure for **{metric['name']}** for the target FY.
3. Do NOT discard candidates based on Consolidated vs Standalone preference or presentation format (table, graph, chart, infographic, footnote, narrative)—return the full candidate pool so our Layer 2 audit engine can evaluate all of them.
4. Ensure every candidate includes its exact verbatim text, value, `entity_context`, descriptive `source_type`, `page_number`, mandatory physical line proofs (`page_verbatim_proof_above` and `page_verbatim_proof_below`), and the `scope_conviction_proof` explaining exactly why the candidate belongs to Consolidated or Standalone scope based on visual surrounding clues (running headers, table titles, or column headings). Record your step-by-step sectional findings in `forensic_reasoning_log`.

If no candidates exist anywhere in the document, return `{{"candidates": []}}`.
"""


def build_finalization_prompt(metric: MetricDef, candidates: list[dict], target_scope: str = "Consolidated") -> str:
    """Prompt for Layer 2 LLM finalization and verification targeted to a specific entity scope."""
    candidates_json = json.dumps(candidates, indent=2)
    layer2_rules = metric.get(
        "layer2_rules",
        "SCOPE PRUNING: Ensure candidate represents the overall company/group. Reject segment-level or subsidiary-only figures.",
    )
    if target_scope == "Consolidated":
        step1_text = """STEP 1: PHYSICAL PAGE CHECK, ACTIVE PAGE REPAIR & CONSOLIDATED SCOPE PRUNING
Inspect the FULL cached PDF visually around each candidate's `page_number` and `verbatim_source_text`:
- 🔧 ACTIVE PAGE-NUMBER REPAIR (CRITICAL): Do NOT blindly reject a genuine disclosure just because Layer 1 cited an off-by-N or printed page number! If a candidate's figure or quote is NOT on its cited `page_number`, check the cached PDF's running headers/tables to locate the ACTUAL physical PDF page where that disclosure appears, and CORRECT `winning_candidate.page_number`, `printed_page_number`, `page_verbatim_proof_above`, `page_verbatim_proof_below`, and `verbatim_source_text` (log `[CORRECTED Page X -> Page Y]`). ONLY reject if the disclosure is completely fabricated / absent from the entire PDF!
- 🔧 ACTIVE VALUE / COLUMN / SIGN REPAIR (CRITICAL): When inspecting the visual table in the PDF, verify that Layer 1 read the exact target Fiscal Year column (not the prior-year comparative column!), preserved negative parentheses `(...)` / minus signs, and matched the row's digits verbatim. If the row is right but the column/sign/digits slipped, CORRECT `final_value` and `winning_candidate.current_year_value` directly from the PDF table and log `[CORRECTED Value old -> new]`.
- 🚨 CONSOLIDATED SCOPE PRUNING & ANOMALY PREVENTION: Our goal is to extract metrics for the OVERALL CONSOLIDATED GROUP. You MUST IMMEDIATELY REJECT any candidate harvested from Segment Reporting (e.g., Note on Segment Information / Note 38/54 / Operating Offerings tables), Subsidiary-only disclosures (e.g., Note 39 water project collections), or Joint-Venture only tables! Furthermore, for Cash Loss, strictly ban Operating Cash Flow (CFO) from the Cash Flow Statement. For Distributable Cash Flow, ban 'available for appropriation' in Indian GAAP reports.
- 🚨 CARO & STATUTORY AUDITOR ANNEXURE EXCLUSION FOR CONSOLIDATED SCOPE: Under Indian Company Law (Companies (Auditor's Report) Order / CARO 2020 Clause xvii, Section 143(11)), statutory auditor annexures and certifications—such as 'Cash Loss incurrence certification' (CARO Clause xvii), 'Working Capital security limits' (CARO Clause ii), or 'Statutory Dues compliance' (CARO Clause vii)—apply STRICTLY AND EXCLUSIVELY to the Standalone parent legal entity! CARO does NOT legally apply to Consolidated group financial statements. Therefore, during this CONSOLIDATED evaluation pass, if any candidate for 'Cash Loss' or 'Cash Loss Incurrence Status' originates from a CARO Clause (xvii) auditor report or standalone statutory annexure, you MUST IMMEDIATELY REJECT IT as out-of-scope for Consolidated group disclosures! Return `final_value: null` for Consolidated Cash Loss unless the group explicitly publishes a formal group-level cash loss statement.
- Record rejections in `rejection_audit_log`: e.g., "[REJECTED Candidate on Page X]: Rejected Segment Report / CARO Standalone annexure figure; out of scope for Consolidated group performance."""

        step3_text = """STEP 3: INDEPENDENT SCOPE CONVICTION AUDIT (CONSOLIDATED FINALIZATION PASS)
Look at ALL harvested candidates that survived Steps 1–2:
- You are executing the CONSOLIDATED disclosures pass. Distrust Layer 1's `entity_context` AND written `scope_conviction_proof` whenever they disagree with the actual visual PDF page! Determine each candidate's true scope directly by inspecting the running header, statement title, and column headers on its ACTUAL physical page in the cached PDF — do not reject a valid candidate merely because Layer 1 mis-tagged it as Standalone, and conversely REJECT any candidate whose actual PDF page/table header is Standalone!
- If the PDF contains NO Consolidated Financial Statements at all (Standalone-only annual report) and the disclosure reflects only the Standalone parent entity, do NOT force it into Consolidated — reject it here so it belongs solely to Standalone.
- 🚨 CONSOLIDATED VS. STANDALONE CELL VERIFICATION (REIT / TRUST PARITY RULE): When evaluating Consolidated disclosures (especially in REITs, InvITs, and multi-entity trusts where Trust-level distributions or Net Distributable Cash Flow / NDCF are reported across both scopes), DO NOT blindly copy or assume that the Consolidated number is identical to the Standalone number! Even if Standalone and Consolidated figures differ by only 0.01M due to rounding across group SPV inputs (`10,625.79 vs 10,625.80`), you MUST verify and extract the exact numerical digits verbatim from the Consolidated Financial Statements / Notes table (`page_number`) during this Consolidated pass.
- Select (and actively repair if needed) the single best Consolidated winning candidate."""
    else:
        step1_text = """STEP 1: PHYSICAL PAGE CHECK, ACTIVE PAGE REPAIR & STANDALONE SCOPE PRUNING
Inspect the FULL cached PDF visually around each candidate's `page_number` and `verbatim_source_text`:
- 🔧 ACTIVE PAGE-NUMBER REPAIR (CRITICAL): Do NOT blindly reject a genuine disclosure just because Layer 1 cited an off-by-N or printed page number! If a candidate's figure or quote is NOT on its cited `page_number`, check the cached PDF's running headers/tables to locate the ACTUAL physical PDF page where that disclosure appears, and CORRECT `winning_candidate.page_number`, `printed_page_number`, `page_verbatim_proof_above`, `page_verbatim_proof_below`, and `verbatim_source_text` (log `[CORRECTED Page X -> Page Y]`). ONLY reject if the disclosure is completely fabricated / absent from the entire PDF!
- 🔧 ACTIVE VALUE / COLUMN / SIGN REPAIR (CRITICAL): When inspecting the visual table in the PDF, verify that Layer 1 read the exact target Fiscal Year column (not the prior-year comparative column!), preserved negative parentheses `(...)` / minus signs, and matched the row's digits verbatim. If the row is right but the column/sign/digits slipped, CORRECT `final_value` and `winning_candidate.current_year_value` directly from the PDF table and log `[CORRECTED Value old -> new]`.
- 🚨 STANDALONE SCOPE PRUNING & ANOMALY PREVENTION: Our goal is to extract metrics for the STANDALONE PARENT COMPANY. Unlike Consolidated disclosures where Segment Reporting is strictly banned, for Standalone disclosures you ARE ALLOWED to evaluate and select candidates from Segment Reporting (e.g., Note on Segment Information / Operating Offerings tables) when they represent the parent entity's core operational disclosures. However, you MUST STILL IMMEDIATELY REJECT any candidate from Subsidiary-only disclosures (since subsidiaries belong solely to Consolidated) or Joint-Venture only tables! Furthermore, for Cash Loss, strictly ban Operating Cash Flow (CFO) from the Cash Flow Statement. For Distributable Cash Flow, ban 'available for appropriation' in Indian GAAP reports.
- Record rejections in `rejection_audit_log`: e.g., "[REJECTED Candidate on Page X]: Rejected Subsidiary figure; out of scope for Standalone parent entity."""

        step3_text = """STEP 3: INDEPENDENT SCOPE CONVICTION AUDIT (STANDALONE FINALIZATION PASS)
Look at ALL harvested candidates that survived Steps 1–2:
- You are executing the STANDALONE disclosures pass. Distrust Layer 1's `entity_context` AND written `scope_conviction_proof` whenever they disagree with the actual visual PDF page! Determine each candidate's true scope directly by inspecting the running header, statement title, and column headers on its ACTUAL physical page in the cached PDF — do not reject a valid candidate merely because Layer 1 mis-tagged it as Consolidated, and conversely REJECT any candidate whose actual PDF page/table header is Consolidated!
- 🚨 TABLE HEADER VS. NARRATIVE CHAPTER BOUNDARY FIREWALL: Be extremely vigilant when evaluating tables embedded within management narrative chapters (such as `Key Financial Performance Ratios` tables inside the Directors' Report or MD&A). Even if the surrounding chapter narrative discusses Standalone parent operations, summary tables embedded on those pages frequently present CONSOLIDATED group figures (`Consolidated ROE`, `Consolidated EBITDA Margin`, `Group Net Debt`). You must inspect the table's structural header and audited statement benchmarks; if the ratio table reflects group/consolidated performance, immediately reject it during this Standalone pass!
- Select (and actively repair if needed) the single best Standalone winning candidate."""

    return f"""AGENTIC FINALIZATION & AUDIT TASK (LAYER 2 - PRECISION SELECTION FOR {target_scope.upper()} SCOPE):

You are an elite financial verification and finalization auditor.
We have harvested {len(candidates)} candidate(s) for the target metric: **{metric['name']}**.
Target Entity Scope for this Evaluation Pass: **{target_scope.upper()}**

METRIC DEFINITION:
{metric['definition']}

SEEK TERMS: {', '.join(metric['accept'])}
REJECT TERMS: {', '.join(metric['reject'])}

🌟 METRIC-SPECIFIC CLEARANCE & FORMULA RULES:
{layer2_rules}

HARVESTED CANDIDATES POOL:
{candidates_json}

YOUR TASK — EXECUTE THESE 4 SELECTION STEPS IN STRICT ORDER:

{step1_text}

STEP 2: METRIC-SPECIFIC FORMULA, PERIOD & ZERO-PROXY VERIFICATION
For surviving whole-company candidates, enforce the METRIC-SPECIFIC CLEARANCE & FORMULA RULES above plus these two universal audit laws:
- Examine the verbatim text: does it prove that required exclusions (like Depreciation, Interest, Taxes, or Exceptional Items) were actually removed?
- 🚨 ZERO-PROXY / INDUSTRY APPLICABILITY RULE: If `{metric['name']}` does not apply to this company's industry or is not explicitly disclosed in the report, you MUST set `final_value: null` and reject all candidates. NEVER invent or substitute a "closest equivalent" (e.g., never substitute EBITDA for banking PPOP, Gross Indebtedness or Debt-Equity ratio for Net Debt, or unrelated CARO clauses like loan defaults `(viii)` for Cash Loss).
- 🚨 FULL-YEAR PERIOD VERIFICATION: Verify that the candidate represents the FULL target fiscal year (`FY`). IMMEDIATELY REJECT single-quarter (`Q1`, `Q2`, `Q3`, `Q4`), half-year (`H1`, `9M`), or quarterly-annualized metrics.
- If a candidate violates any rule (e.g. selecting PBT as EBITDA, or substituting a proxy metric), REJECT IMMEDIATELY!
- Record rejections: e.g., "[REJECTED Candidate on Page Y]: Violated Proof of Exclusions rule / wrong period / invalid proxy."

{step3_text}

STEP 4: SOURCE TYPE HIERARCHY & FINAL SELECTION (STATUTORY AUDIT PRECEDENCE)
Among remaining candidates, apply strict hierarchy: AUDITED_TABLE > NOTES_TABLE > MD&A_TABLE > FOOTNOTE > NARRATIVE_PARAGRAPH / CHARTS.
- 🚨 GENERAL STATUTORY AUDITED STATEMENTS PRECEDENCE: Primary Audited Financial Statements (`AUDITED_TABLE`: P&L, Balance Sheet, Cash Flow) and formal Notes (`NOTES_TABLE`) carry the auditor's primary True & Fair View statutory assurance under ICAI SA 700 / ISA 700. They hold ABSOLUTE PRECEDENCE over narrative chapters (`Directors' Report`, `MD&A`), infographic KPI boxes, and voluntary investor highlights. Whenever a candidate found in an `AUDITED_TABLE` or formal `NOTES_TABLE` / `MD&A_TABLE` conflicts with a candidate found in a front-of-report `NARRATIVE_PARAGRAPH` or `KPI_HIGHLIGHTS_BOX`, you MUST ALWAYS reject the narrative highlight and select the formal statement/table candidate! Front-of-report management summaries frequently conflate Consolidated figures or sub-slice KPIs into narrative highlights.
- 🚨 STRICT VERBATIM-PAGE BINDING (WITH ACTIVE REPAIR): When returning your final `winning_candidate`, its `verbatim_source_text`, `current_year_value`, and `page_number` MUST all match the actual PDF page you visually verified in the cached document. NEVER cross-contaminate one row's quote with another row's number, and DO fix wrong `page_number` or column/sign errors before emitting!
Select (or actively repair) the single winning candidate and output matching `FinalizedMetricPOC3` schema.

OUTPUT DECISION:
Select the single winning candidate, repair any L1 page/value/column/sign error visually verified from the cached PDF (logging `[CORRECTED ...]` in `rejection_audit_log`), and set `final_value` to the verified `current_year_value` (with `winning_candidate` populated).
If all candidates are rejected in Steps 1-4, set `final_value: null`, `winning_candidate: null`, and explain all rejections in `rejection_audit_log`.

Return JSON matching the `FinalizedMetricPOC3` schema:
```json
{{
  "metric_target": "{metric['name']}",
  "final_value": "string or null",
  "winning_candidate": {{ ...candidate object or null... }},
  "is_standalone_fallback_active": {"true" if target_scope == "Standalone" else "false"},
  "rejection_audit_log": [
    "[ACCEPTED Winner on Page X]: Primary Audited Table in {target_scope} scope matching exact definition.",
    "[REJECTED Candidate on Page Y]: Scope rejected during {target_scope} pass."
  ],
  "final_forensic_summary": "One summary paragraph explaining the selection for {target_scope} scope."
}}
```
CRITICAL OUTPUT RULE: Return ONLY valid JSON parseable by `json.loads()`.
"""

