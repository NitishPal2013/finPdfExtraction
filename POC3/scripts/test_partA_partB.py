#!/usr/bin/env python3
"""
Deterministic Offline Verification Suite for Order 1 (Part A Pure-JSON Cleanup)
and Order 2 (Part B Gemini Vision Scope Lock, Page-Anchor Check, Paired-Scope
Escalation, L2 Active Correction Prompt, and Metrics/Extractor Hardening).

Zero API calls, zero PyMuPDF (`fitz`) usage in Part A modules, zero Drive mutations.
"""
from __future__ import annotations

import ast
import asyncio
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from POC3.core.cleanup import apply_pure_json_cleanup, apply_pure_json_post_cleanup
from POC3.core import decisions_l2
from POC3.core.extractor import _apply_pbt_safety_with_repair, _enforce_standalone_only_lock
from POC3.core.metrics import METRIC_METADATA
from POC3.core.prompt import build_finalization_prompt

SCRATCH_ROOT = Path("/Users/fti/.gemini/antigravity-cli/brain/2c77bc69-7a8b-42b2-9044-8a330ea37f64/scratch")


def test_zero_fitz_in_part_a() -> None:
    for rel in ("POC3/core/cleanup.py", "POC3/scripts/apply_phase1_cleanup.py"):
        src = (_PROJECT_ROOT / rel).read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all("fitz" not in alias.name for alias in node.names), f"Unexpected import fitz in {rel}"
            elif isinstance(node, ast.ImportFrom):
                assert not (node.module and "fitz" in node.module), f"Unexpected from fitz import in {rel}"
    print("[PASS] test_zero_fitz_in_part_a")


def test_part_a_scratch_22_and_idempotency() -> None:
    files = sorted(
        [
            f
            for d in ("client_audit", "random8_audit")
            for f in (SCRATCH_ROOT / d).glob("*.json")
            if f.name != "manifest.json"
        ]
    )
    assert len(files) == 22, f"Expected 22 scratch JSONs, found {len(files)}"

    pass1_changes = 0
    pass2_changes = 0
    for jf in files:
        raw = json.loads(jf.read_text(encoding="utf-8"))
        cleaned1, ch1, _ = apply_pure_json_cleanup(raw, stem=jf.stem)
        pass1_changes += len(ch1)
        cleaned2, ch2, _ = apply_pure_json_cleanup(cleaned1, stem=jf.stem)
        pass2_changes += len(ch2)
        assert ch2 == [], f"Non-idempotent second pass on {jf.name}: {ch2}"
        assert cleaned1["finalized_consolidated_metrics"] == cleaned2["finalized_consolidated_metrics"]
        assert cleaned1["finalized_standalone_metrics"] == cleaned2["finalized_standalone_metrics"]

    assert pass1_changes == 27, f"Expected 27 Pass-1 changes across 22 scratch JSONs, got {pass1_changes}"
    assert pass2_changes == 0, f"Expected 0 Pass-2 changes, got {pass2_changes}"
    print(f"[PASS] test_part_a_scratch_22_and_idempotency (pass1={pass1_changes}, pass2={pass2_changes})")


def test_metrics_and_prompt_hardening() -> None:
    by_name = {m["name"]: m for m in METRIC_METADATA}

    adj_ebitda = by_name["Adjusted EBITDA"]
    assert "Profit before Finance Costs, Depreciation and Exceptional Items" not in adj_ebitda["accept"]
    assert "boilerplate" in adj_ebitda["layer2_rules"].lower() or "distinct" in adj_ebitda["definition"].lower()

    adj_ebit = by_name["Adjusted EBIT"]
    assert "Profit before finance costs, tax and exceptional items" not in adj_ebit["accept"]

    cash_e = by_name["Cash Earnings"]
    assert "Cash Earnings Per Share" in cash_e["reject"]
    assert "Cash EPS" in cash_e["reject"]

    for cl_name in ("Cash Loss", "Cash Loss Incurrence Status"):
        assert "caro 2016" in by_name[cl_name]["layer2_rules"].lower()

    sample_cand = [{"current_year_value": "100", "page_number": 5, "verbatim_source_text": "EBITDA 100"}]
    for scope in ("Consolidated", "Standalone"):
        p_txt = build_finalization_prompt(by_name["EBITDA"], sample_cand, target_scope=scope)
        assert "ACTIVE PAGE-NUMBER REPAIR" in p_txt
        assert "ACTIVE VALUE / COLUMN / SIGN REPAIR" in p_txt
        assert "Distrust Layer 1's `entity_context` AND written `scope_conviction_proof`" in p_txt
    print("[PASS] test_metrics_and_prompt_hardening")


async def _run_part_b_async_checks() -> None:
    # Index lookup for EBITDA & Net Debt in METRIC_METADATA
    idx_map = {m["name"]: idx for idx, m in enumerate(METRIC_METADATA)}
    ebitda_idx = idx_map["EBITDA"]
    net_debt_idx = idx_map["Net Debt"]

    with tempfile.NamedTemporaryFile(suffix=".pdf") as tmp_pdf:
        pdf_p = Path(tmp_pdf.name)

        # Case 1: Single-call mode + Standalone-only PDF (all chunks say NO to Consolidated)
        harvested_1 = {
            "EBITDA": [
                {
                    "metric_target": "EBITDA",
                    "current_year_value": "7063",
                    "entity_context": "Consolidated",
                    "page_number": 9,
                    "table_or_section": "MD Communique",
                    "verbatim_source_text": "EBITDA stood at Rs. 7,063 Million.",
                }
            ]
        }

        async def mock_post_standalone_only(client, api_key, questions, emit, **kwargs):
            # Single-call mode must NOT add anchored_ questions
            assert not any(k.startswith("anchored_") for k in questions)
            assert "doc_has_consolidated_statements" in questions
            answers = {
                "doc_has_consolidated_statements": {"noul": 0.04},
                f"scope_{ebitda_idx}_0": {
                    "choice": "Consolidated",
                    "probabilities": {"Consolidated": 0.92, "Standalone": 0.08, "Invalid_Scope": 0.0},
                },
                f"valid_{ebitda_idx}_0": {"noul": 0.91},
                f"winner_{ebitda_idx}_Consolidated": {
                    "choice": "cand_0",
                    "probabilities": {"cand_0": 0.92, "NONE": 0.08},
                    "confidence": 0.92,
                },
                f"winner_{ebitda_idx}_Standalone": {
                    "choice": "NONE",
                    "probabilities": {"NONE": 0.95},
                    "confidence": 0.95,
                },
            }
            return {"answers": answers, "usage": {"total_input_tokens": 1000, "total_output_tokens": 0}}

        with patch.object(decisions_l2, "_resolve_api_key", return_value="fake-key"), \
             patch.object(decisions_l2, "get_pdf_page_count", return_value=40), \
             patch.object(decisions_l2, "_post_decisions_with_retry", side_effect=mock_post_standalone_only):
            res1 = await decisions_l2.run_decisions_layer2(
                pdf_path=pdf_p,
                harvested_candidates=harvested_1,
                fy_year="FY26 / March 31, 2026",
                emit=lambda _m: None,
            )

        assert res1.is_standalone_only is True
        cons_eb = next(m for m in res1.finalized_consolidated if m["metric_target"] == "EBITDA")
        std_eb = next(m for m in res1.finalized_standalone if m["metric_target"] == "EBITDA")
        assert cons_eb["final_value"] is None, "Consolidated must be cleared when PDF is Standalone-only"
        assert std_eb["final_value"] == "7063", "Standalone must receive moved winner"
        assert std_eb["winning_candidate"]["entity_context"] == "Standalone"
        assert all(sc != "Consolidated" for _, sc in res1.low_confidence_slots)

        # Case 2: Multi-slice mode where slice 1 had 0 candidates -> follow-up safety check finds Cons=0.95!
        harvested_2 = {
            "EBITDA": [
                {
                    "metric_target": "EBITDA",
                    "current_year_value": "500",
                    "entity_context": "Consolidated",
                    "page_number": 20,  # Only in slice 0 (1..85); slice 1 (76..170) has 0 candidates!
                    "table_or_section": "Highlights",
                    "verbatim_source_text": "EBITDA 500 Cr",
                }
            ]
        }
        seen_ranges = []

        async def mock_post_followup_prevents_lock(client, api_key, questions, emit, **kwargs):
            pr = kwargs.get("page_range")
            seen_ranges.append(pr)
            if "winner_" + str(ebitda_idx) + "_Consolidated" in questions:
                # Slice 0 contains no Consolidated statutory statements itself
                assert f"anchored_{ebitda_idx}_0" in questions
                return {
                    "answers": {
                        "doc_has_consolidated_statements": {"noul": 0.10},
                        f"anchored_{ebitda_idx}_0": {"noul": 0.88},
                        f"scope_{ebitda_idx}_0": {
                            "choice": "Consolidated",
                            "probabilities": {"Consolidated": 0.90, "Standalone": 0.10, "Invalid_Scope": 0.0},
                        },
                        f"valid_{ebitda_idx}_0": {"noul": 0.90},
                        f"winner_{ebitda_idx}_Consolidated": {
                            "choice": "cand_0",
                            "probabilities": {"cand_0": 0.90, "NONE": 0.10},
                            "confidence": 0.90,
                        },
                        f"winner_{ebitda_idx}_Standalone": {
                            "choice": "NONE",
                            "probabilities": {"NONE": 0.95},
                            "confidence": 0.95,
                        },
                    },
                    "usage": {"total_input_tokens": 500, "total_output_tokens": 0},
                }
            # Follow-up check on Slice 1 (unqueried slice) finds Consolidated Financial Statements!
            return {
                "answers": {"doc_has_consolidated_statements": {"noul": 0.95}},
                "usage": {"total_input_tokens": 200, "total_output_tokens": 0},
            }

        with patch.object(decisions_l2, "_resolve_api_key", return_value="fake-key"), \
             patch.object(decisions_l2, "get_pdf_page_count", return_value=160), \
             patch.object(decisions_l2, "_post_decisions_with_retry", side_effect=mock_post_followup_prevents_lock):
            res2 = await decisions_l2.run_decisions_layer2(
                pdf_path=pdf_p,
                harvested_candidates=harvested_2,
                fy_year="FY26 / March 31, 2026",
                file_uri="files/mock_uri",
                emit=lambda _m: None,
            )

        assert res2.is_standalone_only is False, "Safety follow-up on unqueried slice must prevent false Standalone-only lock"
        assert res2.has_consolidated_prob == 0.95
        assert len(seen_ranges) == 2

        # Case 3: Multi-slice Page-Anchor Mismatch (<0.40) + Paired-Scope Escalation
        harvested_3 = {
            "Net Debt": [
                {
                    "metric_target": "Net Debt",
                    "current_year_value": "1,468.87",
                    "entity_context": "Consolidated",
                    "page_number": 50,  # Wrong page in slice 0 while real table is on p.140 (slice 1)!
                    "table_or_section": "Note 44.1.1",
                    "verbatim_source_text": "Net debt 1,468.87",
                }
            ]
        }

        async def mock_post_anchor_and_paired(client, api_key, questions, emit, **kwargs):
            if f"anchored_{net_debt_idx}_0" in questions:
                return {
                    "answers": {
                        "doc_has_consolidated_statements": {"noul": 0.90},
                        f"anchored_{net_debt_idx}_0": {"noul": 0.12},
                        f"scope_{net_debt_idx}_0": {
                            "choice": "Standalone",
                            "probabilities": {"Consolidated": 0.05, "Standalone": 0.95, "Invalid_Scope": 0.0},
                        },
                        # High valid score on wrong chunk would normally skip escalation if anchor didn't catch it!
                        f"valid_{net_debt_idx}_0": {"noul": 0.95},
                        f"winner_{net_debt_idx}_Consolidated": {
                            "choice": "NONE",
                            "probabilities": {"NONE": 0.95},
                            "confidence": 0.95,
                        },
                        f"winner_{net_debt_idx}_Standalone": {
                            "choice": "cand_0",
                            "probabilities": {"cand_0": 0.92, "NONE": 0.08},
                            "confidence": 0.92,
                        },
                    },
                    "usage": {"total_input_tokens": 500, "total_output_tokens": 0},
                }
            return {"answers": {"doc_has_consolidated_statements": {"noul": 0.90}}, "usage": {}}

        with patch.object(decisions_l2, "_resolve_api_key", return_value="fake-key"), \
             patch.object(decisions_l2, "get_pdf_page_count", return_value=160), \
             patch.object(decisions_l2, "_post_decisions_with_retry", side_effect=mock_post_anchor_and_paired):
            res3 = await decisions_l2.run_decisions_layer2(
                pdf_path=pdf_p,
                harvested_candidates=harvested_3,
                fy_year="FY26 / March 31, 2026",
                file_uri="files/mock_uri",
                emit=lambda _m: None,
            )

        assert res3.page_anchor_mismatches == [("Net Debt", 0)]
        assert ("Net Debt", "Standalone") in res3.low_confidence_slots
        assert ("Net Debt", "Consolidated") in res3.low_confidence_slots, "Paired-Scope Escalation must also add Cons when Cons=None"
    print("[PASS] test_part_b_decisions_vision_checks")


def test_extractor_runtime_repair_and_post_cleanup() -> None:
    # 1. Runtime PBT repair succeeds when non-PBT candidate exists on same page
    cands = [
        {"current_year_value": "826.23", "page_number": 18, "entity_context": "Consolidated", "verbatim_source_text": "Profit before exceptional items and tax 826.23"},
        {"current_year_value": "1291", "page_number": 18, "entity_context": "Consolidated", "verbatim_source_text": "EBITDA `1,291 Crores"},
    ]
    fin_ok = {
        "metric_target": "EBITDA",
        "final_value": "826.23",
        "winning_candidate": dict(cands[0]),
        "rejection_audit_log": [],
    }
    repaired_val = _apply_pbt_safety_with_repair(fin_ok, cands, "EBITDA", "Consolidated", "EBITDA-Cons", emit=lambda _m: None)
    assert repaired_val == "1291"
    assert fin_ok["winning_candidate"]["verbatim_source_text"] == "EBITDA `1,291 Crores"

    # 2. Runtime PBT rejection still fires when NO non-PBT candidate exists
    only_pbt = [cands[0]]
    fin_rej = {
        "metric_target": "EBIT",
        "final_value": "826.23",
        "winning_candidate": dict(cands[0]),
        "rejection_audit_log": [],
    }
    rej_val = _apply_pbt_safety_with_repair(fin_rej, only_pbt, "EBIT", "Consolidated", "EBIT-Cons", emit=lambda _m: None)
    assert rej_val is None
    assert fin_rej["final_value"] is None

    # 3. Post-escalation standalone lock + inline Part A cleanup
    cons_list = [
        {"metric_target": m["name"], "final_value": None, "winning_candidate": None, "rejection_audit_log": []}
        for m in METRIC_METADATA
    ]
    std_list = [
        {"metric_target": m["name"], "final_value": None, "winning_candidate": None, "rejection_audit_log": []}
        for m in METRIC_METADATA
    ]
    cons_map = {m["metric_target"]: m for m in cons_list}
    std_map = {m["metric_target"]: m for m in std_list}
    cons_map["EBITDA"]["final_value"] = "500"
    cons_map["EBITDA"]["winning_candidate"] = {"entity_context": "Consolidated", "verbatim_source_text": "EBITDA 500"}
    _enforce_standalone_only_lock(cons_list, std_list, max_cons_prob=0.10, emit=lambda _m: None)
    assert cons_map["EBITDA"]["final_value"] is None
    assert std_map["EBITDA"]["final_value"] == "500"

    std_map["PPOP"]["final_value"] = "500"
    std_map["PPOP"]["winning_candidate"] = {"verbatim_source_text": "Operating profit before Interest and Depreciation", "table_or_section": "Highlights"}
    std_map["Cash Earnings"]["final_value"] = "12.5"
    std_map["Cash Earnings"]["winning_candidate"] = {"verbatim_source_text": "Cash Earnings Per Share (Rs.) 12.50", "table_or_section": "Ratios"}
    std_map["Cash Loss Incurrence Status"]["final_value"] = "false"
    std_map["Cash Loss Incurrence Status"]["winning_candidate"] = {"page_number": 56, "table_or_section": "Annexure A to Independent Auditor's Report", "verbatim_source_text": "No default"}
    changes = apply_pure_json_post_cleanup(cons_list, std_list, {}, fy_year="FY18 / March 31, 2018")
    assert len(changes) == 3
    assert std_map["PPOP"]["final_value"] is None
    assert std_map["Cash Earnings"]["final_value"] is None
    assert std_map["Cash Loss Incurrence Status"]["final_value"] is None
    print("[PASS] test_extractor_runtime_repair_and_post_cleanup")


def main() -> None:
    test_zero_fitz_in_part_a()
    test_part_a_scratch_22_and_idempotency()
    test_metrics_and_prompt_hardening()
    asyncio.run(_run_part_b_async_checks())
    test_extractor_runtime_repair_and_post_cleanup()
    print("\nALL_PARTA_PARTB_TESTS_PASSED")


if __name__ == "__main__":
    main()
