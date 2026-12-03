#!/usr/bin/env python3
"""
Stratified 100-PDF Production Benchmark for POC3 (3-Layer Hybrid Pipeline).

Tests 100 diverse PDFs across all 3 size brackets (Small: 39, Medium: 49, Large: 12),
prioritizing all 85 PDFs with existing audited baselines (`_POC3_batch3.xlsx` / `_POC3.xlsx`),
writing isolated results into `analysis/benchmark_100/` (never overwriting baselines).

Measures empirically:
  1. Real API Cost (INR & USD) per bracket + projected 4,412-PDF spend & margin vs ₹20/₹40/₹75
  2. Real Wall-Clock Latency (avg, median, P90) per bracket + projected 4,412-PDF runtime
  3. Exact Accuracy / Agreement across 85 × 74 = 6,290 audited metric-scope slots

Crash-resumable via atomic `analysis/benchmark_100/benchmark_progress.json`.

Usage:
    source .nair/bin/activate
    python POC3/scripts/run_100pdf_benchmark.py --workers 3
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import openpyxl

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from POC3.core.extractor import DEFAULT_MODEL, run_extraction
from POC3.export.excel_export import export_to_excel
from POC3.pipeline.chunker import get_pdf_page_count
from POC3.pipeline.paths import derive_paths

BENCH_DIR = _PROJECT_ROOT / "analysis" / "benchmark_100"
PROGRESS_FILE = BENCH_DIR / "benchmark_progress.json"
REPORT_MD = BENCH_DIR / "BENCHMARK_100_REPORT.md"

CLIENT_RATES = {"Small": 20.0, "Medium": 40.0, "Large": 75.0}
CORPUS_COUNTS_4412 = {"Small": 1766, "Medium": 2320, "Large": 326}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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


def _compare_against_baseline(base_xlsx: Path, res_cons: list[dict], res_std: list[dict]) -> dict[str, Any]:
    wb = openpyxl.load_workbook(base_xlsx, data_only=True)
    cons_s = next((s for s in wb.sheetnames if "Consol" in s), None)
    std_s = next((s for s in wb.sheetnames if "Stand" in s), None)
    b_cons = {str(r[0]).strip(): r[1] for r in wb[cons_s].iter_rows(min_row=2, values_only=True) if r and r[0]} if cons_s else {}
    b_std = {str(r[0]).strip(): r[1] for r in wb[std_s].iter_rows(min_row=2, values_only=True) if r and r[0]} if std_s else {}
    wb.close()

    d_cons = {m["metric_target"]: m.get("final_value") for m in res_cons}
    d_std = {m["metric_target"]: m.get("final_value") for m in res_std}

    matches = total = nn_base = nn_match = 0
    diffs = []
    for scope, bm, dm in (("Consolidated", b_cons, d_cons), ("Standalone", b_std, d_std)):
        for k, bv in bm.items():
            total += 1
            nb, nd = _norm(bv), _norm(dm.get(k))
            if nb is not None:
                nn_base += 1
            if nb == nd:
                matches += 1
                if nb is not None:
                    nn_match += 1
            else:
                diffs.append({"scope": scope, "metric": k, "baseline": bv, "new": dm.get(k)})
    return {
        "matches": matches,
        "total_slots": total,
        "agreement_pct": round(matches / total * 100, 2) if total else 0.0,
        "non_null_base": nn_base,
        "non_null_match": nn_match,
        "diffs": diffs,
    }


def select_stratified_100() -> list[dict[str, Any]]:
    """Select exactly 100 stratified PDFs (39 Small, 49 Medium, 12 Large), prioritizing audited baselines."""
    seen: set[tuple[str, str]] = set()
    by_bracket: dict[str, list[dict[str, Any]]] = {"Small": [], "Medium": [], "Large": []}

    for folder in ("pdfs_small", "pdfs_medium", "pdfs_large", "pdfs"):
        base = _PROJECT_ROOT / folder
        if not base.exists():
            continue
        for pdf in sorted(base.rglob("*.pdf")):
            if any(x in pdf.name for x in ("_chunk", "_audit", "_gs_compressed", "_compressed", "_screen", "_slice")):
                continue
            comp = pdf.parent.name
            stem = pdf.stem
            key = (comp.lower(), stem.lower())
            if key in seen:
                continue
            seen.add(key)
            pages = get_pdf_page_count(pdf)
            if pages <= 0:
                continue
            b = "Small" if pages <= 200 else ("Medium" if pages <= 400 else "Large")
            b3 = pdf.parent / f"{stem}_POC3_batch3.xlsx"
            b1 = pdf.parent / f"{stem}_POC3.xlsx"
            base_xlsx = b3 if b3.exists() else (b1 if b1.exists() else None)
            by_bracket[b].append({
                "key": f"{comp}/{stem}.pdf",
                "company": comp,
                "year_stem": stem,
                "pdf_path": str(pdf),
                "pages": pages,
                "size_mb": round(pdf.stat().st_size / (1024 * 1024), 2),
                "bracket": b,
                "baseline_xlsx": str(base_xlsx) if base_xlsx else None,
            })

    # Prioritize PDFs with baselines first in each bracket
    for b in by_bracket:
        by_bracket[b].sort(key=lambda x: (0 if x["baseline_xlsx"] else 1, x["company"].lower(), x["year_stem"]))

    targets = {"Small": 39, "Medium": 49, "Large": 12}
    cohort: list[dict[str, Any]] = []
    for b in ("Small", "Medium", "Large"):
        cohort.extend(by_bracket[b][: targets[b]])
    return cohort


def _atomic_save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def build_summary_report(state: dict) -> str:
    items = [v for v in state["pdfs"].values() if v.get("status") == "COMPLETED"]
    failed = [v for v in state["pdfs"].values() if v.get("status") == "FAILED"]
    lines = [
        "# 100-PDF Production Benchmark Report (3-Layer Hybrid Pipeline)",
        f"**Updated:** {_now_iso()} | **Completed:** {len(items)}/{len(state['pdfs'])} | **Failed:** {len(failed)}",
        "",
        "## Bracket-Wise Cost, Latency & Accuracy",
        "| Bracket | Done | Avg Pages | Avg Cost (₹) | Max Cost (₹) | Client Rate | Actual Margin | Avg Latency | P90 Latency | Slot Agreement (vs Baseline) | Non-Null Recall |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    proj_4412_api = 0.0
    for b in ("Small", "Medium", "Large"):
        grp = [x for x in items if x["bracket"] == b]
        if not grp:
            continue
        avg_p = statistics.mean(x["pages"] for x in grp)
        costs = [x["cost_inr"] for x in grp]
        avg_c = statistics.mean(costs)
        max_c = max(costs)
        lats = sorted(x["elapsed_s"] for x in grp)
        avg_l = statistics.mean(lats)
        p90_l = lats[min(len(lats) - 1, int(0.9 * len(lats)))]
        rate = CLIENT_RATES[b]
        margin = (1 - avg_c / rate) * 100
        proj_4412_api += avg_c * CORPUS_COUNTS_4412[b]

        acc_grp = [x["accuracy"] for x in grp if x.get("accuracy")]
        if acc_grp:
            tot_m = sum(a["matches"] for a in acc_grp)
            tot_s = sum(a["total_slots"] for a in acc_grp)
            nn_m = sum(a["non_null_match"] for a in acc_grp)
            nn_b = sum(a["non_null_base"] for a in acc_grp)
            acc_str = f"{tot_m}/{tot_s} ({tot_m/tot_s*100:.2f}%)"
            nn_str = f"{nn_m}/{nn_b} ({nn_m/nn_b*100:.1f}%)" if nn_b else "—"
        else:
            acc_str = nn_str = "—"

        lines.append(
            f"| **{b}** | {len(grp)} | {avg_p:.0f} | **₹{avg_c:.2f}** | ₹{max_c:.2f} | ₹{rate:.0f} | **{margin:.1f}%** | {avg_l:.1f}s | {p90_l:.1f}s | {acc_str} | {nn_str} |"
        )

    if items:
        tot_cost = sum(x["cost_inr"] for x in items)
        avg_cost = tot_cost / len(items)
        avg_lat = statistics.mean(x["elapsed_s"] for x in items)
        avg_l0 = statistics.mean(x.get("l0_shortlisted", 37) for x in items)
        acc_all = [x["accuracy"] for x in items if x.get("accuracy")]
        tot_m = sum(a["matches"] for a in acc_all)
        tot_s = sum(a["total_slots"] for a in acc_all)
        nn_m = sum(a["non_null_match"] for a in acc_all)
        nn_b = sum(a["non_null_base"] for a in acc_all)
        lines.extend([
            "",
            "## Overall Totals & 4,412-PDF Projection",
            f"- **100-PDF Actual Spend:** ₹{tot_cost:,.2f} (Avg **₹{avg_cost:.2f}/PDF**)",
            f"- **Avg Layer 0 Shortlist:** **{avg_l0:.1f} / 37 metrics** (pruned **{(1 - avg_l0/37)*100:.1f}%** of Layer 1 calls)",
            f"- **Avg Latency:** **{avg_lat:.1f}s / PDF**",
            f"- **Overall Slot Agreement ({len(acc_all)} audited PDFs):** **{tot_m}/{tot_s} ({tot_m/tot_s*100:.2f}%)**" if tot_s else "",
            f"- **Overall Non-Null Metric Match:** **{nn_m}/{nn_b} ({nn_m/nn_b*100:.1f}%)**" if nn_b else "",
            f"- **Projected Real API Cost for all 4,412 PDFs:** **₹{proj_4412_api:,.0f}** vs. **₹1,52,570** client extraction billing (**{(1 - proj_4412_api/152570)*100:.1f}% gross margin**)",
        ])

    return "\n".join(lines) + "\n"


async def main() -> None:
    parser = argparse.ArgumentParser(description="Run 100-PDF stratified production benchmark.")
    parser.add_argument("--workers", type=int, default=3, help="Parallel PDFs (default: 3)")
    parser.add_argument("--limit", type=int, default=100, help="Number of PDFs to run (default: 100)")
    args = parser.parse_args()

    BENCH_DIR.mkdir(parents=True, exist_ok=True)
    if PROGRESS_FILE.exists():
        state = json.loads(PROGRESS_FILE.read_text(encoding="utf-8"))
        # Reset stale PROCESSING from any previous interrupt
        for v in state["pdfs"].values():
            if v.get("status") == "PROCESSING":
                v["status"] = "PENDING"
    else:
        cohort = select_stratified_100()[: args.limit]
        state = {
            "started_at": _now_iso(),
            "updated_at": _now_iso(),
            "pdfs": {
                c["key"]: {**c, "status": "PENDING", "cost_inr": 0.0, "elapsed_s": 0.0, "error": None}
                for c in cohort
            },
        }
        _atomic_save(PROGRESS_FILE, state)

    queue: asyncio.Queue[str] = asyncio.Queue()
    for k, v in state["pdfs"].items():
        if v.get("status") != "COMPLETED":
            queue.put_nowait(k)

    done_init = sum(1 for v in state["pdfs"].values() if v.get("status") == "COMPLETED")
    print("=" * 80)
    print(f"100-PDF PRODUCTION BENCHMARK (L0 Decisions + L1 Flash-Lite + Hybrid L2)")
    print(f"Total: {len(state['pdfs'])} PDFs | Already Done: {done_init} | Remaining: {queue.qsize()} | Workers: {args.workers}")
    print("=" * 80, flush=True)

    lock = asyncio.Lock()
    cooldown_until = 0.0
    abort_402 = False
    t_wall_start = time.time()

    async def worker(wid: int) -> None:
        nonlocal cooldown_until, abort_402
        while not abort_402:
            try:
                key = queue.get_nowait()
            except asyncio.QueueEmpty:
                break

            now = time.time()
            if cooldown_until > now:
                await asyncio.sleep(cooldown_until - now)
            if abort_402:
                queue.task_done()
                break

            entry = state["pdfs"][key]
            async with lock:
                entry["status"] = "PROCESSING"
                _atomic_save(PROGRESS_FILE, state)

            t0 = time.time()
            try:
                doc_paths = derive_paths(
                    Path(entry["pdf_path"]),
                    company_name=entry["company"],
                    year_stem=entry["year_stem"],
                )
                result = await asyncio.wait_for(
                    run_extraction(
                        doc_paths,
                        model=DEFAULT_MODEL,
                        concurrency=4,
                        l2_mode="hybrid",
                        decisions_confidence_threshold=0.85,
                        l0_prescreen=True,
                        l0_threshold=0.12,
                        progress_callback=(lambda _m: None),
                    ),
                    timeout=720.0,
                )
                elapsed = round(time.time() - t0, 1)
                tot = result.totals

                # Save isolated xlsx
                safe_name = f"{entry['company'].replace('/', '_')}_{entry['year_stem']}.xlsx"
                out_xlsx = BENCH_DIR / "outputs" / safe_name
                out_xlsx.parent.mkdir(parents=True, exist_ok=True)
                export_to_excel(result, out_xlsx)

                acc = None
                if entry.get("baseline_xlsx") and Path(entry["baseline_xlsx"]).exists():
                    acc = _compare_against_baseline(
                        Path(entry["baseline_xlsx"]),
                        result.finalized_consolidated_metrics,
                        result.finalized_standalone_metrics,
                    )

                async with lock:
                    entry.update({
                        "status": "COMPLETED",
                        "elapsed_s": elapsed,
                        "cost_usd": tot.get("total_cost_usd", 0.0),
                        "cost_inr": tot.get("total_cost_inr", 0.0),
                        "decisions_cost_inr": tot.get("decisions_cost_inr", 0.0),
                        "tokens_in": tot.get("tokens_in", 0),
                        "tokens_out": tot.get("tokens_out", 0),
                        "decisions_tokens_in": tot.get("decisions_tokens_in", 0),
                        "l0_shortlisted": tot.get("l0_shortlisted_metrics", 37),
                        "l2_escalated": tot.get("l2_escalated_slots", 0),
                        "cons_found": tot.get("metrics_found_cons", 0),
                        "std_found": tot.get("metrics_found_std", 0),
                        "accuracy": acc,
                        "error": None,
                    })
                    state["updated_at"] = _now_iso()
                    _atomic_save(PROGRESS_FILE, state)
                    done_n = sum(1 for v in state["pdfs"].values() if v.get("status") == "COMPLETED")
                    tot_spend = sum(v.get("cost_inr", 0.0) for v in state["pdfs"].values() if v.get("status") == "COMPLETED")
                    acc_tag = f"Acc={acc['agreement_pct']}%" if acc else "NoBase"
                    print(
                        f"[{done_n:3d}/{len(state['pdfs'])}] [W{wid}] OK  {entry['bracket']:6s} ({entry['pages']:3d}p) "
                        f"{entry['company'][:26]:26s} {entry['year_stem']:4s} | "
                        f"L0={entry['l0_shortlisted']:2d}/37 Esc={entry['l2_escalated']:2d} | "
                        f"₹{entry['cost_inr']:5.2f} | {elapsed:5.1f}s | {acc_tag:10s} | Spend=₹{tot_spend:,.1f}",
                        flush=True,
                    )
                    if done_n % 10 == 0:
                        REPORT_MD.write_text(build_summary_report(state), encoding="utf-8")

            except Exception as e:
                err_s = str(e)
                elapsed = round(time.time() - t0, 1)
                if "402" in err_s and "prepayment" in err_s.lower():
                    abort_402 = True
                    async with lock:
                        entry.update({"status": "PENDING", "elapsed_s": 0.0, "error": None})
                        _atomic_save(PROGRESS_FILE, state)
                    print(f"[ABORT 402] Prepayment credits depleted — pausing cleanly so remaining PDFs stay PENDING.", flush=True)
                    break
                if "429" in err_s or "RESOURCE_EXHAUSTED" in err_s:
                    cooldown_until = max(cooldown_until, time.time() + 30.0)
                async with lock:
                    entry.update({"status": "FAILED", "elapsed_s": elapsed, "error": err_s[:400]})
                    _atomic_save(PROGRESS_FILE, state)
                print(
                    f"[FAIL] [W{wid}] {entry['bracket']:6s} {entry['company'][:26]} {entry['year_stem']} "
                    f"({elapsed:.1f}s): {err_s[:120]}",
                    flush=True,
                )
            finally:
                queue.task_done()

    await asyncio.gather(*(worker(i + 1) for i in range(args.workers)))

    report = build_summary_report(state)
    REPORT_MD.write_text(report, encoding="utf-8")
    print(f"\nWall-clock time: {(time.time() - t_wall_start)/60:.1f} mins\n")
    print(report, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
