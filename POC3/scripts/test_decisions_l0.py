#!/usr/bin/env python3
"""
Phase 0 Gate Test: Layer 0 Presence Pre-Screening with Google Gemini Decisions API (`gemini-decision-1`).

Uses the EXACT rich per-metric Layer 1 definitions, accepted synonyms (`accept`),
and trap exclusions (`reject`) from `POC3/metrics.py` inside a SINGLE batched
`v1beta/decisions` call (37 `noul` questions over the COMPLETE PDF via Files API URI,
with cloud `page_options` slicing if >380 pages).

Evaluates Recall & L1 Call Pruning across thresholds (0.05..0.50) against existing
`_POC3.xlsx` (finalized non-null metrics) and `_POC3.json` (Layer 1 candidates).

Usage:
    source .nair/bin/activate
    python POC3/test_decisions_l0.py --dirs pdfs_small pdfs_medium
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
import sys
from pathlib import Path
from typing import Any

import httpx
import openpyxl

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from POC3.pipeline.chunker import get_pdf_page_count
from POC3.core.decisions_l2 import DECISIONS_ENDPOINT, DECISIONS_MODEL, INR_PER_USD, MAX_PAGES_SINGLE_CALL
from POC3.core.gemini_client import _resolve_api_key, make_sync_client
from POC3.core.metrics import METRIC_METADATA


def _norm(v: Any) -> Any:
    if v is None:
        return None
    s = str(v).strip()
    if s.upper() in ("", "NONE", "N/A", "-", "0 CANDIDATES", "REJECTED ALL"):
        return None
    return s


def _read_finalized_non_null(xlsx_path: Path) -> set[str]:
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    found: set[str] = set()
    for sname in wb.sheetnames:
        if "Consol" in sname or "Stand" in sname:
            ws = wb[sname]
            for row in ws.iter_rows(min_row=2, values_only=True):
                if row and row[0] and _norm(row[1]) is not None:
                    found.add(str(row[0]).strip())
    return found


def build_l0_questions(company: str, fy_year: str) -> dict[str, dict]:
    """Build 37 rich `noul` presence questions using the exact Layer 1 definitions/accept/reject rules."""
    questions: dict[str, dict] = {}
    for idx, m in enumerate(METRIC_METADATA):
        accept_str = ", ".join(m["accept"])
        reject_str = ", ".join(m["reject"])
        questions[f"m_{idx}"] = {
            "type": "noul",
            "instructions": (
                f"Company: {company} | Target Period: {fy_year}. "
                f"Scan the ENTIRE document across ALL sections and ALL media formats (audited tables, footnotes, "
                f"MD&A, narrative paragraphs, charts, graphs, infographics, KPI boxes, Directors' Report, Auditor/CARO report, "
                f"both Consolidated and Standalone). "
                f"Does this document explicitly disclose ANY figure or status for the target metric **{m['name']}** for {fy_year}?\n"
                f"DEFINITION: {m['definition']}\n"
                f"ACCEPTED SYNONYMS / SEEK TERMS: {accept_str}\n"
                f"EXCLUDE / DIFFERENTIATE FROM: {reject_str}\n"
                f"Answer YES if any valid mention, synonym, or candidate for {m['name']} ({fy_year}) appears anywhere in the PDF."
            ),
        }
    return questions


async def _call_decisions(
    client: httpx.AsyncClient,
    api_key: str,
    file_uri: str,
    questions: dict[str, dict],
    page_range: tuple[int, int] | None = None,
) -> dict[str, Any]:
    doc_part: dict[str, Any] = {
        "type": "document",
        "uri": file_uri,
        "mime_type": "application/pdf",
    }
    if page_range is not None:
        doc_part["processing"] = {
            "type": "static",
            "page_options": {"start_page": page_range[0], "end_page": page_range[1]},
        }
    payload = {
        "model": DECISIONS_MODEL,
        "input": [doc_part],
        "questions": questions,
    }
    for attempt in range(1, 5):
        resp = await client.post(
            DECISIONS_ENDPOINT,
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            json=payload,
            timeout=240.0,
        )
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code in (429, 500, 502, 503, 504):
            await asyncio.sleep(2.0 * attempt)
            continue
        raise RuntimeError(f"Decisions API HTTP {resp.status_code}: {resp.text[:400]}")
    raise RuntimeError("Decisions API failed after retries")


async def evaluate_pdf(pdf_path: Path, base_json: Path, base_xlsx: Path, api_key: str) -> dict[str, Any]:
    d = json.loads(base_json.read_text(encoding="utf-8"))
    company = d.get("company", pdf_path.parent.name)
    fy_year = d.get("fy_year", "FY")
    harvested = d.get("harvested_candidates", {})
    l1_present = {m for m, cands in harvested.items() if cands}
    finalized_present = _read_finalized_non_null(base_xlsx)

    sync_client = make_sync_client()
    t0 = time.time()
    uploaded = sync_client.files.upload(file=str(pdf_path))
    while "ACTIVE" not in str(sync_client.files.get(name=uploaded.name).state):
        await asyncio.sleep(1.0)
    ref = sync_client.files.get(name=uploaded.name)

    try:
        questions = build_l0_questions(company, fy_year)
        pages = get_pdf_page_count(pdf_path)

        async with httpx.AsyncClient() as http_client:
            # gemini-decision-1 uses ~1,200-1,600 tokens/page (text+image) + ~23K L0 question tokens
            # -> safe single-call page cap is ~130 pages; larger PDFs auto-use cloud page_options slices!
            max_pages_l0 = 130
            if pages <= max_pages_l0:
                res = await _call_decisions(http_client, api_key, ref.uri, questions, page_range=None)
                probs = {
                    METRIC_METADATA[i]["name"]: float(res["answers"][f"m_{i}"]["noul"])
                    for i in range(len(METRIC_METADATA))
                }
                in_tokens = res.get("usage", {}).get("total_input_tokens", 0)
            else:
                num_slices = max(2, (pages + max_pages_l0 - 1) // max_pages_l0)
                base_span = (pages + num_slices - 1) // num_slices
                slices = [
                    (max(1, s * base_span + 1 - (5 if s > 0 else 0)), pages if s == num_slices - 1 else min(pages, (s + 1) * base_span))
                    for s in range(num_slices)
                ]
                slice_res = await asyncio.gather(
                    *(_call_decisions(http_client, api_key, ref.uri, questions, page_range=pr) for pr in slices)
                )
                probs = {}
                for i, m in enumerate(METRIC_METADATA):
                    probs[m["name"]] = max(float(r["answers"][f"m_{i}"]["noul"]) for r in slice_res)
                in_tokens = sum(r.get("usage", {}).get("total_input_tokens", 0) for r in slice_res)

        elapsed = round(time.time() - t0, 1)
        cost_usd = (in_tokens / 1_000_000) * 0.10
        cost_inr = round(cost_usd * INR_PER_USD, 2)

        print(
            f">>> {pdf_path.parent.name}/{pdf_path.name} ({pages}p): "
            f"Finalized={len(finalized_present)}/37 | L1_Cands={len(l1_present)}/37 | "
            f"Tokens={in_tokens:,} | Cost=₹{cost_inr:.2f} | Time={elapsed}s"
        )
        return {
            "pdf": f"{pdf_path.parent.name}/{pdf_path.name}",
            "pages": pages,
            "in_tokens": in_tokens,
            "cost_inr": cost_inr,
            "elapsed_s": elapsed,
            "probs": probs,
            "l1_present": sorted(l1_present),
            "finalized_present": sorted(finalized_present),
        }
    finally:
        try:
            sync_client.files.delete(name=uploaded.name)
        except Exception:
            pass


async def main() -> None:
    parser = argparse.ArgumentParser(description="Test Decisions API as Layer 0 presence pre-screener.")
    parser.add_argument("--dirs", nargs="+", default=["pdfs_small", "pdfs_medium"], help="Directories to scan")
    args = parser.parse_args()

    api_key = _resolve_api_key()
    targets: list[tuple[Path, Path, Path]] = []
    for dname in args.dirs:
        base = (_PROJECT_ROOT / dname).resolve()
        for bj in sorted(base.rglob("*_POC3.json")):
            stem = bj.name.replace("_POC3.json", "")
            pdf = bj.parent / f"{stem}.pdf"
            bx = bj.parent / f"{stem}_POC3.xlsx"
            if pdf.exists() and bx.exists():
                targets.append((pdf, bj, bx))

    print(f"Found {len(targets)} PDFs with _POC3.json + _POC3.xlsx baselines.\n")
    records = []
    for pdf, bj, bx in targets:
        rec = await evaluate_pdf(pdf, bj, bx, api_key)
        records.append(rec)

    # Save raw results for inspection
    out_path = _PROJECT_ROOT / "analysis" / "l0_prescreen_benchmark.json"
    out_path.write_text(json.dumps(records, indent=2), encoding="utf-8")

    # Threshold sweep report
    total_finalized = sum(len(r["finalized_present"]) for r in records)
    total_l1 = sum(len(r["l1_present"]) for r in records)
    total_slots = len(records) * len(METRIC_METADATA)
    avg_cost = sum(r["cost_inr"] for r in records) / len(records)

    print("\n" + "=" * 84)
    print(f"L0 PRESENCE PRE-SCREEN BENCHMARK ({len(records)} PDFs, {total_slots} metric checks, Avg L0 Cost: ₹{avg_cost:.2f}/PDF)")
    print(f"Baseline totals: {total_finalized} Finalized non-null metrics | {total_l1} L1-candidate metrics")
    print("=" * 84)
    print(f"{'Threshold':>10} | {'Finalized Recall':>18} | {'L1 Cand Recall':>16} | {'Avg Passed / 37':>15} | {'L1 Calls Saved':>14}")
    print("-" * 84)

    for thresh in (0.05, 0.10, 0.15, 0.20, 0.30, 0.50):
        fin_hit = 0
        l1_hit = 0
        passed = 0
        fns = []
        for r in records:
            for m_name, p in r["probs"].items():
                is_pass = p >= thresh
                if is_pass:
                    passed += 1
                if m_name in r["finalized_present"]:
                    if is_pass:
                        fin_hit += 1
                    else:
                        fns.append((r["pdf"], m_name, p))
                if m_name in r["l1_present"] and is_pass:
                    l1_hit += 1
        fin_rec = fin_hit / total_finalized * 100 if total_finalized else 100.0
        l1_rec = l1_hit / total_l1 * 100 if total_l1 else 100.0
        avg_pass = passed / len(records)
        saved_pct = (1 - passed / total_slots) * 100
        print(
            f"  P >= {thresh:4.2f} | {fin_hit:3d}/{total_finalized:<3d} ({fin_rec:6.2f}%) | "
            f"{l1_hit:3d}/{total_l1:<3d} ({l1_rec:6.2f}%) | {avg_pass:15.2f} | {saved_pct:13.1f}%"
        )
        if thresh in (0.10, 0.15, 0.20) and fns:
            for pdf_name, m_name, p in fns:
                print(f"             -> FN @ {thresh:.2f}: [{pdf_name}] {m_name} (P={p:.3f})")
    print("=" * 84)


if __name__ == "__main__":
    asyncio.run(main())
