#!/usr/bin/env python3
"""
Benchmark & regression runner for `POC3/decisions_l2.py` against existing `_POC3.xlsx` baselines.

Usage:
    source .nair/bin/activate
    python POC3/test_decisions_l2.py --dir pdfs_small
    python POC3/test_decisions_l2.py --pdf "pdfs_small/A P L Apollo Tubes Ltd/14.pdf"
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import openpyxl

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from POC3.core.decisions_l2 import DECISIONS_MODEL, run_decisions_layer2
from POC3.export.excel_export import export_to_excel
from POC3.core.metrics import METRIC_METADATA


def _norm(v: Any) -> Any:
    if v is None:
        return None
    s = str(v).strip()
    if s.upper() in ("", "NONE", "N/A", "-", "0 CANDIDATES", "REJECTED ALL"):
        return None
    s = s.replace("%", "").replace(",", "").replace("₹", "").replace("Rs.", "").replace("Rs", "").strip().lower()
    for w in ("crore", "crores", "cr", "lakh", "lakhs", "lac", "lacs", "million", "millions", "mn", "billion", "billions", "bn", "inr", "usd"):
        s = s.replace(w, "").strip()
    try:
        return round(float(s), 4)
    except ValueError:
        return s


def _read_xlsx_sheet(wb: openpyxl.Workbook, keyword: str) -> dict[str, Any]:
    sheet_name = next((s for s in wb.sheetnames if keyword in s), None)
    if not sheet_name:
        return {}
    ws = wb[sheet_name]
    out: dict[str, Any] = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row and row[0]:
            out[str(row[0]).strip()] = row[1]
    return out


async def _bench_one(pdf_path: Path, baseline_json: Path, threshold: float) -> dict[str, Any]:
    baseline = json.loads(baseline_json.read_text(encoding="utf-8"))
    harvested = baseline.get("harvested_candidates", {})
    fy_year = baseline.get("fy_year", "FY")
    company = baseline.get("company", pdf_path.parent.name)

    res = await run_decisions_layer2(
        pdf_path=pdf_path,
        harvested_candidates=harvested,
        fy_year=fy_year,
        confidence_threshold=threshold,
    )

    cons_cov = {m["metric_target"]: (m.get("final_value") is not None) for m in res.finalized_consolidated}
    std_cov = {m["metric_target"]: (m.get("final_value") is not None) for m in res.finalized_standalone}

    out_xlsx = pdf_path.parent / f"{pdf_path.stem}_POC3_decisions_test.xlsx"
    result_obj = SimpleNamespace(
        company_display=company,
        fy_year=fy_year,
        model=f"L1:flash-lite + L2:{DECISIONS_MODEL}",
        totals={
            "metrics_total": len(METRIC_METADATA),
            "metrics_found_cons": sum(1 for v in cons_cov.values() if v),
            "metrics_found_std": sum(1 for v in std_cov.values() if v),
            "tokens_in": res.input_tokens,
            "tokens_out": res.output_tokens,
            "tokens_cached_hits": 0,
            "total_cost_usd": round(res.cost_usd, 4),
            "total_cost_inr": res.cost_inr,
            "elapsed_seconds": res.elapsed_seconds,
        },
        finalized_consolidated_metrics=res.finalized_consolidated,
        finalized_standalone_metrics=res.finalized_standalone,
        harvested_candidates=harvested,
        consolidated_coverage=cons_cov,
        standalone_coverage=std_cov,
    )
    export_to_excel(result_obj, out_xlsx)

    base_xlsx = pdf_path.parent / f"{pdf_path.stem}_POC3.xlsx"
    wb = openpyxl.load_workbook(base_xlsx, data_only=True)
    dwb = openpyxl.load_workbook(out_xlsx, data_only=True)
    assert dwb.sheetnames == wb.sheetnames, f"Sheet mismatch: {dwb.sheetnames} vs {wb.sheetnames}"

    b_cons = _read_xlsx_sheet(wb, "Consol")
    b_std = _read_xlsx_sheet(wb, "Stand")
    d_cons = {m["metric_target"]: m.get("final_value") for m in res.finalized_consolidated}
    d_std = {m["metric_target"]: m.get("final_value") for m in res.finalized_standalone}

    matches, total, diffs = 0, 0, []
    for scope, bm, dm in (("Consolidated", b_cons, d_cons), ("Standalone", b_std, d_std)):
        for k in bm:
            total += 1
            if _norm(bm.get(k)) == _norm(dm.get(k)):
                matches += 1
            else:
                diffs.append((scope, k, bm.get(k), dm.get(k)))

    print(
        f">>> {pdf_path.parent.name}/{pdf_path.name}: {matches}/{total} ({matches/total*100:.1f}%) | "
        f"Cost: ₹{res.cost_inr:.2f} | Time: {res.elapsed_seconds}s | "
        f"Low-conf slots: {len(res.low_confidence_slots)} | Sheets identical: YES"
    )
    for sc, k, bv, dv in diffs:
        print(f"    DIFF [{sc}] {k}: Flash-L2={bv!r} vs Decisions-L2={dv!r}")
    return {"matches": matches, "total": total, "cost_inr": res.cost_inr, "elapsed": res.elapsed_seconds}


async def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark POC3/decisions_l2.py against _POC3.xlsx baselines.")
    parser.add_argument("--dir", help="Directory containing company folders")
    parser.add_argument("--pdf", help="Single PDF path to test")
    parser.add_argument("--threshold", type=float, default=0.85)
    args = parser.parse_args()

    targets: list[tuple[Path, Path]] = []
    if args.pdf:
        p = (_PROJECT_ROOT / args.pdf).resolve()
        bj = p.parent / f"{p.stem}_POC3.json"
        targets.append((p, bj))
    else:
        base = (_PROJECT_ROOT / (args.dir or "pdfs_small")).resolve()
        for bj in sorted(base.rglob("*_POC3.json")):
            p = bj.parent / f"{bj.name.replace('_POC3.json', '')}.pdf"
            if p.exists():
                targets.append((p, bj))

    if not targets:
        print("No PDF + _POC3.json baseline pairs found.")
        sys.exit(1)

    results = [await _bench_one(p, bj, args.threshold) for p, bj in targets]
    tot_m = sum(r["matches"] for r in results)
    tot_s = sum(r["total"] for r in results)
    print(f"\nSUMMARY ({len(results)} PDF(s)): {tot_m}/{tot_s} ({tot_m/tot_s*100:.2f}%)")


if __name__ == "__main__":
    asyncio.run(main())
