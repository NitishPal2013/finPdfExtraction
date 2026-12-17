#!/usr/bin/env python3
"""
Deterministic unit tests for Non-Null Verification & Correction support
in `POC3/scripts/apply_agent_patches.py`.

Zero API calls, zero PyMuPDF (`fitz`), zero Drive mutations.
"""
from __future__ import annotations

import ast
import json
import subprocess
import sys
import tempfile
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from POC3.core.metrics import METRIC_NAMES
from POC3.scripts.apply_agent_patches import validate_patch_record


def _make_blank_poc3_json(company: str, fy_year: str, cons_vals: dict | None = None, std_vals: dict | None = None) -> dict:
    cons_vals = cons_vals or {}
    std_vals = std_vals or {}

    def _build_list(vals: dict, scope: str) -> list[dict]:
        out = []
        for m in METRIC_NAMES:
            if m in vals:
                v, pg, sec, verb = vals[m]
                out.append({
                    "metric_target": m,
                    "final_value": v,
                    "winning_candidate": {
                        "metric_target": m,
                        "entity_context": scope,
                        "source_type": "DIRECTORS_REPORT_TABLE",
                        "verbatim_source_text": verb,
                        "declared_unit": "Rs. in crores",
                        "current_year_value": v,
                        "page_number": pg,
                        "table_or_section": sec,
                    },
                    "rejection_audit_log": [],
                    "final_forensic_summary": "",
                })
            else:
                out.append({
                    "metric_target": m,
                    "final_value": None,
                    "winning_candidate": None,
                    "rejection_audit_log": [],
                    "final_forensic_summary": "",
                })
        return out

    cons = _build_list(cons_vals, "Consolidated")
    std = _build_list(std_vals, "Standalone")
    return {
        "company": company,
        "fy_year": fy_year,
        "model": "gemini-test",
        "totals": {
            "metrics_found_cons": len(cons_vals),
            "metrics_found_std": len(std_vals),
        },
        "finalized_consolidated_metrics": cons,
        "finalized_standalone_metrics": std,
        "harvested_candidates": {},
    }


def _run_cli(args: list[str]) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(_PROJECT_ROOT / "POC3/scripts/apply_agent_patches.py"), *args]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, f"CLI failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return res


def test_zero_fitz() -> None:
    src = (_PROJECT_ROOT / "POC3/scripts/apply_agent_patches.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all("fitz" not in a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert not (node.module and "fitz" in node.module)
    print("[PASS] test_zero_fitz")


def test_validate_non_null_verdicts() -> None:
    st, norm, reason = validate_patch_record({
        "company": "Test Co",
        "fy_short": "FY25",
        "scope": "Consolidated",
        "metric_target": "EBITDA",
        "verdict": "CONFIRMED_CORRECT",
        "pdf_is_standalone_only": False,
    })
    assert st == "CONFIRMED_CORRECT" and norm is None, (st, reason)

    st, norm, reason = validate_patch_record({
        "company": "Test Co",
        "fy_short": "FY25",
        "scope": "Consolidated",
        "metric_target": "EBITDA",
        "verdict": "CONFIRMED_FALSE_POSITIVE",
        "notes": "short",
    })
    assert st == "REJECTED", (st, reason)

    st, norm, reason = validate_patch_record({
        "company": "Campus Activewear Ltd",
        "fy_short": "FY24",
        "scope": "Consolidated",
        "metric_target": "EBITDA Margin",
        "verdict": "CONFIRMED_FALSE_POSITIVE",
        "notes": "Campus FY24 is standalone-only and Standalone EBITDA Margin 14.87% is already populated.",
        "pdf_is_standalone_only": True,
    })
    assert st == "ACCEPTED" and norm is not None and norm["verified_value"] is None, (st, reason)

    # scope_conviction_proof fallback + PDF_MISMATCH clearing under CONFIRMED_FALSE_POSITIVE
    st, norm, reason = validate_patch_record({
        "company": "Anupam Rasayan India Ltd",
        "fy_short": "FY22",
        "scope": "Standalone",
        "metric_target": "EBIT Margin",
        "verdict": "CONFIRMED_FALSE_POSITIVE",
        "notes": "",
        "scope_conviction_proof": "Operating Profit Margin 29% is PBDIT margin over Total Income, not EBIT.",
    })
    assert st == "ACCEPTED" and norm is not None and "PBDIT margin" in norm["notes"], (st, reason)

    st, norm, reason = validate_patch_record({
        "company": "Affle (India) Ltd",
        "fy_short": "FY24",
        "scope": "Consolidated",
        "metric_target": "EBIT",
        "verdict": "CONFIRMED_FALSE_POSITIVE",
        "notes": "PDF_MISMATCH: actual report is BASF India Ltd FY24.",
    })
    assert st == "ACCEPTED" and norm is not None and norm["is_pdf_mismatch"] is True, (st, reason)

    # Short-key aliases (verb/sec/proof from batch 36)
    st, norm, reason = validate_patch_record({
        "company": "Graphite India Ltd",
        "fy_short": "FY14",
        "scope": "Consolidated",
        "metric_target": "EBITDA",
        "verdict": "WRONG_VALUE_FIX",
        "verified_value": "294.77",
        "page_number": 16,
        "sec": "Directors' Report - Financial Results",
        "verb": "Profit before providing Finance Costs, Depreciation and Tax 294.77",
        "proof": "Consolidated columns.",
        "notes": "Replaced post-interest PBDT with true EBITDA.",
    })
    assert st == "ACCEPTED" and norm is not None and norm["table_or_section"] == "Directors' Report - Financial Results", (st, reason)

    st, norm, reason = validate_patch_record({
        "company": "Campus Activewear Ltd",
        "fy_short": "FY25",
        "scope": "Consolidated",
        "target_scope": "Standalone",
        "metric_target": "Cash Loss",
        "verdict": "WRONG_SCOPE_MOVE",
        "verified_value": "NOT_INCURRED",
        "declared_unit": "Unstated",
        "page_number": 143,
        "table_or_section": "CARO clause 3(xvii)",
        "verbatim_source_text": "The Company has not incurred cash losses in the current financial year.",
        "notes": "CARO applies to Standalone, moved from Consolidated.",
    })
    assert st == "ACCEPTED" and norm is not None and norm["target_scope"] == "Standalone", (st, reason)

    st, _, _ = validate_patch_record({
        "company": "Campus Activewear Ltd",
        "fy_short": "FY25",
        "scope": "Standalone",
        "target_scope": "Consolidated",
        "metric_target": "Cash Loss",
        "verdict": "WRONG_SCOPE_MOVE",
        "verified_value": "NOT_INCURRED",
        "page_number": 143,
        "table_or_section": "CARO clause 3(xvii)",
        "verbatim_source_text": "The Company has not incurred cash losses.",
        "notes": "Moving CARO into Consolidated must be rejected.",
    })
    assert st == "REJECTED", "CARO guard should reject moving CARO into Consolidated"
    print("[PASS] test_validate_non_null_verdicts")


def test_apply_campus_move_fp_fix_value_and_no_fix2_resurrection() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        drive_dir = tmp / "Complete Annual Reports"
        patches_dir = tmp / "non_null_patches"
        backup_dir = tmp / "backups"
        report_dir = tmp / "reports"
        comp_dir = drive_dir / "Campus Activewear Ltd"
        comp_dir.mkdir(parents=True)
        patches_dir.mkdir(parents=True)

        # Include split-brain harvested_candidates + rejection logs so apply_pure_json_cleanup
        # Fix 2 WOULD resurrect Consolidated EBITDA Margin if post-cleanup clear protection wasn't active!
        doc = _make_blank_poc3_json(
            "Campus Activewear Ltd",
            "2024-25",
            cons_vals={
                "EBITDA": ("258.22", 46, "Board's Report", "EBITDA 258.22 215.34"),
                "EBITDA Margin": ("16.07", 46, "Board's Report", "EBITDA margin 16.07%"),
                "Net Debt": ("(1,615)", 15, "KPI", "Net Debt (1,615)"),
            },
            std_vals={
                "EBIT": ("165.92", 213, "Note 49j", "EBIT 165.92"),
                "EBITDA Margin": ("16.07%", 46, "Board's Report", "EBITDA margin 16.07%"),
            },
        )
        doc["harvested_candidates"] = {
            "Net Debt": [
                {
                    "metric_target": "Net Debt",
                    "current_year_value": "(1,615)",
                    "page_number": 15,
                    "verbatim_source_text": "Net Debt (1,615)",
                }
            ]
        }
        # Inject split-brain rejection log signature matching Fix 2 for Consolidated Net Debt
        cons_nd = next(m for m in doc["finalized_consolidated_metrics"] if m["metric_target"] == "Net Debt")
        std_nd = next(m for m in doc["finalized_standalone_metrics"] if m["metric_target"] == "Net Debt")
        cons_nd["rejection_audit_log"] = []
        std_nd["rejection_audit_log"] = [
            "[CAND_0 REJECTED (Standalone)]: val='(1,615)' p.15 | pred_scope=Consolidated, P(valid)=0.95"
        ]
        cons_nd["rejection_audit_log"] = [
            "Page 15 belongs to Standalone figures"
        ]

        jf = comp_dir / "25_POC3.json"
        jf.write_text(json.dumps(doc), encoding="utf-8")

        patch_records = [
            # 1. WRONG_SCOPE_MOVE: Cons EBITDA 258.22 -> Standalone EBITDA (blank in Std)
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
                "scope_conviction_proof": "Note 49j confirms Company has no subsidiary; standalone figure.",
                "notes": "Standalone-only PDF; moved EBITDA from Consolidated to Standalone.",
                "pdf_is_standalone_only": True,
            },
            # 2. WRONG_SCOPE_MOVE where Std ALREADY has EBITDA Margin -> clears Cons without overwriting Std
            {
                "company": "Campus Activewear Ltd",
                "fy_short": "FY25",
                "pdf_file": "Campus Activewear Ltd/25.pdf",
                "scope": "Consolidated",
                "target_scope": "Standalone",
                "metric_target": "EBITDA Margin",
                "verdict": "WRONG_SCOPE_MOVE",
                "verified_value": "16.07",
                "declared_unit": "%",
                "page_number": 46,
                "table_or_section": "Board's Report",
                "verbatim_source_text": "EBITDA margin 16.07%",
                "scope_conviction_proof": "Standalone-only report.",
                "notes": "Cons EBITDA Margin belongs to Standalone, where 16.07% already exists.",
                "pdf_is_standalone_only": True,
            },
            # 3. CONFIRMED_FALSE_POSITIVE on Cons Net Debt (must clear & NOT be resurrected by Fix 2)
            {
                "company": "Campus Activewear Ltd",
                "fy_short": "FY25",
                "pdf_file": "Campus Activewear Ltd/25.pdf",
                "scope": "Consolidated",
                "metric_target": "Net Debt",
                "verdict": "CONFIRMED_FALSE_POSITIVE",
                "notes": "No consolidated statements in FY25 PDF; infographic Net Debt is standalone Rs million.",
                "pdf_is_standalone_only": True,
            },
            # 4. WRONG_VALUE_FIX on Standalone EBIT (page/value tweak)
            {
                "company": "Campus Activewear Ltd",
                "fy_short": "FY25",
                "pdf_file": "Campus Activewear Ltd/25.pdf",
                "scope": "Standalone",
                "metric_target": "EBIT",
                "verdict": "WRONG_VALUE_FIX",
                "verified_value": "165.93",
                "declared_unit": "Rs. in crores",
                "page_number": 213,
                "table_or_section": "Note 49j Ratios",
                "verbatim_source_text": "EBIT 165.93",
                "scope_conviction_proof": "Standalone Notes to Accounts.",
                "notes": "Corrected rounding from 165.92 to 165.93.",
                "pdf_is_standalone_only": True,
            },
        ]
        (patches_dir / "instinct_nn_01.json").write_text(json.dumps(patch_records), encoding="utf-8")

        _run_cli([
            "--dir", str(drive_dir),
            "--patches-dir", str(patches_dir),
            "--apply",
            "--backup-dir", str(backup_dir),
            "--report-dir", str(report_dir),
            "--report-name", "non_null_test_report.json",
        ])

        updated = json.loads(jf.read_text(encoding="utf-8"))
        u_cons = {m["metric_target"]: m["final_value"] for m in updated["finalized_consolidated_metrics"]}
        u_std = {m["metric_target"]: m["final_value"] for m in updated["finalized_standalone_metrics"]}

        assert u_cons["EBITDA"] is None, u_cons["EBITDA"]
        assert u_cons["EBITDA Margin"] is None, u_cons["EBITDA Margin"]
        assert u_cons["Net Debt"] is None, f"Fix 2 resurrected Cons Net Debt! {u_cons['Net Debt']}"
        assert u_std["EBITDA"] == "258.22", u_std["EBITDA"]
        assert u_std["EBITDA Margin"] == "16.07%", "Existing Std EBITDA Margin should not be overwritten"
        assert u_std["EBIT"] == "165.93", u_std["EBIT"]
        assert updated["totals"]["metrics_found_cons"] == 0, updated["totals"]
        assert updated["totals"]["metrics_found_std"] == 3, updated["totals"]
        assert (report_dir / "non_null_test_report.json").exists()
        assert (comp_dir / "25_POC3.xlsx").exists()
        assert (comp_dir / "Campus Activewear Ltd_Megasheet.xlsx").exists()
        assert (drive_dir / "final_extractions_consolidated.xlsx").exists()
        assert (drive_dir / "final_extractions_standalone.xlsx").exists()
    print("[PASS] test_apply_campus_move_fp_fix_value_and_no_fix2_resurrection")


def test_standalone_only_contradiction_guard_and_legacy_move() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        pdir = tmp / "patches"
        pdir.mkdir()
        (pdir / "batch.json").write_text(
            json.dumps([
                {
                    "company": "Campus Activewear Ltd",
                    "fy_short": "FY25",
                    "scope": "Standalone",
                    "metric_target": "EBIT",
                    "verdict": "CONFIRMED_CORRECT",
                    "pdf_is_standalone_only": True,
                },
                {
                    "company": "Campus Activewear Ltd",
                    "fy_short": "FY25",
                    "scope": "Consolidated",
                    "metric_target": "EBITDA",
                    "verdict": "CONFIRMED_CORRECT",
                    "pdf_is_standalone_only": True,
                },
                # Legacy FN WRONG_SCOPE_MOVE without target_scope still accepted
                {
                    "company": "Other Co",
                    "fy_short": "FY25",
                    "scope": "Standalone",
                    "metric_target": "EBITDA",
                    "verdict": "WRONG_SCOPE_MOVE",
                    "verified_value": "100",
                    "page_number": 12,
                    "verbatim_source_text": "Standalone EBITDA 100",
                    "notes": "Legacy FN move without target_scope.",
                },
            ]),
            encoding="utf-8",
        )
        res = _run_cli(["--patches-dir", str(pdir), "--validate-only"])
        assert "CONFIRMED_CORRECT: 1" in res.stdout, res.stdout
        assert "ACCEPTED         : 1" in res.stdout, res.stdout
        assert "REJECTED         : 1" in res.stdout, res.stdout
        assert "contradiction: Consolidated CONFIRMED_CORRECT on pdf_is_standalone_only=True PDF" in res.stdout, res.stdout
    print("[PASS] test_standalone_only_contradiction_guard_and_legacy_move")


def main() -> None:
    test_zero_fitz()
    test_validate_non_null_verdicts()
    test_apply_campus_move_fp_fix_value_and_no_fix2_resurrection()
    test_standalone_only_contradiction_guard_and_legacy_move()
    print("\nALL_NON_NULL_PATCH_TESTS_PASSED")


if __name__ == "__main__":
    main()
