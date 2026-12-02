#!/usr/bin/env python3
"""
Colab & Drive-Friendly Phased Scale Runner for POC3 (Crash-Resumable JSON Ledger).

Designed to run directly from a single terminal command (or Google Colab cell)
against a mounted Google Drive folder:
  - Supports BOTH folder layouts automatically:
      1) `<DATA_DIR>/<Company Name>/<YearFolder>/<any>.pdf`  (picks YearFolder as FY!)
      2) `<DATA_DIR>/<Company Name>/<year>.pdf`              (picks filename stem as FY!)
  - Supports 2-Phase execution (`--phase phase_1 --company-start 0 --company-limit 150`,
    then `--phase phase_2 --company-start 150`).
  - Uses a human-readable, crash-safe JSON progress tracker (`phase_progress_<phase>.json`)
    written atomically (`.tmp` -> `fsync` -> `os.replace`) straight to Google Drive.
  - Zero-hassle restart: re-running the exact same command automatically skips all
    completed PDFs and resumes right where it left off.
  - Builds all 3 Deliverable Tiers from Tab 1:
      Tier 1: Per-PDF `_POC3.xlsx` + `_POC3.json`
      Tier 2: Per-Company `<Company>_Megasheet.xlsx` (built as each company completes)
      Tier 3: Global `final_extractions_consolidated.xlsx` & `final_extractions_standalone.xlsx`
              (incrementally updated every `--merge-every` PDFs + at end of phase)

Usage:
    python POC3/scripts/run_colab_phase.py \
      --data-dir "/content/drive/MyDrive/Annual_Reports" \
      --output-dir "/content/drive/MyDrive/Annual_Reports_Outputs" \
      --phase phase_1 --company-start 0 --company-limit 150 \
      --l0-prescreen --l2-mode hybrid --workers 2
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from POC3.core.extractor import DEFAULT_MODEL, run_extraction
from POC3.export.excel_export import export_to_excel
from POC3.export.master_builder import build_company_megasheet, build_global_master_sheets
from POC3.pipeline.paths import derive_paths, normalize_fy_label


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _extract_year_stem(text: str) -> str | None:
    """Extract a 2- or 4-digit year stem from folder/file name (e.g., '2013', 'FY13', '2024-25', '13')."""
    # Prefer 4-digit year 20xx
    m4 = re.search(r"(20\d{2})", text)
    if m4:
        return m4.group(1)
    # Match FYxx or standalone 2-digit year 05..35
    m2 = re.search(r"(?:FY\s*|_)(\d{2})\b|^(\d{2})$", text, re.IGNORECASE)
    if m2:
        return m2.group(1) or m2.group(2)
    digits = re.sub(r"\D", "", text)
    if len(digits) in (2, 4):
        return digits
    return None


def discover_pdfs(
    data_dir: Path,
    company_start: int = 0,
    company_limit: int | None = None,
) -> tuple[list[str], list[dict[str, str]]]:
    """
    Scan `data_dir` for company folders and discover PDFs under BOTH layouts:
      - Layout A: `<data_dir>/<Company>/<YearFolder>/*.pdf` (YearFolder name -> FY)
      - Layout B: `<data_dir>/<Company>/<year>.pdf`         (filename stem -> FY)
    """
    all_company_dirs = sorted(
        [d for d in data_dir.iterdir() if d.is_dir() and not d.name.startswith(".")],
        key=lambda p: p.name.lower(),
    )
    end_idx = (company_start + company_limit) if company_limit is not None else len(all_company_dirs)
    selected_dirs = all_company_dirs[company_start:end_idx]

    tasks: list[dict[str, str]] = []
    selected_names: list[str] = []

    for comp_dir in selected_dirs:
        company = comp_dir.name
        selected_names.append(company)

        # Layout A: Year subdirectories inside company folder
        year_subdirs = sorted(
            [d for d in comp_dir.iterdir() if d.is_dir() and not d.name.startswith(".")],
            key=lambda p: p.name.lower(),
        )
        found_in_subdirs = False
        for ydir in year_subdirs:
            year_stem = _extract_year_stem(ydir.name)
            if not year_stem:
                continue
            pdfs = sorted(
                [p for p in ydir.glob("*.pdf") if not p.name.endswith("_audit_pages.pdf") and "_chunk" not in p.name]
            )
            for pdf in pdfs:
                found_in_subdirs = True
                rel_key = str(pdf.relative_to(data_dir)).replace("\\", "/")
                fy_short = f"FY{year_stem[-2:]}"
                tasks.append({
                    "key": rel_key,
                    "company": company,
                    "year_stem": year_stem,
                    "fy_short": fy_short,
                    "fy_full": normalize_fy_label(year_stem),
                    "pdf_path": str(pdf),
                })

        # Layout B: Direct `<year>.pdf` files inside company folder (if no year subdirs matched)
        if not found_in_subdirs:
            pdfs = sorted(
                [p for p in comp_dir.glob("*.pdf") if not p.name.endswith("_audit_pages.pdf") and "_chunk" not in p.name]
            )
            for pdf in pdfs:
                year_stem = _extract_year_stem(pdf.stem) or pdf.stem
                rel_key = str(pdf.relative_to(data_dir)).replace("\\", "/")
                fy_short = f"FY{year_stem[-2:]}" if year_stem.isdigit() else year_stem
                tasks.append({
                    "key": rel_key,
                    "company": company,
                    "year_stem": year_stem,
                    "fy_short": fy_short,
                    "fy_full": normalize_fy_label(year_stem),
                    "pdf_path": str(pdf),
                })

    return selected_names, tasks


class JsonProgressLedger:
    """Crash-safe, human-readable JSON state file persisted on Google Drive."""

    def __init__(self, path: Path, phase: str, data_dir: str, output_dir: str):
        self.path = path
        self.phase = phase
        self.data_dir = data_dir
        self.output_dir = output_dir
        self._lock = asyncio.Lock()
        self.state: dict[str, Any] = self._load_or_init()

    def _load_or_init(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                return json.loads(self.path.read_text(encoding="utf-8"))
            except Exception as e:
                print(f"[WARNING] Corrupt progress JSON ({e}); backing up and recreating...")
                backup = self.path.with_suffix(".corrupt.bak")
                self.path.rename(backup)
        return {
            "phase": self.phase,
            "data_dir": self.data_dir,
            "output_dir": self.output_dir,
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
            "summary": {},
            "pdfs": {},
        }

    def _recompute_summary(self) -> None:
        pdfs = self.state["pdfs"]
        completed = [v for v in pdfs.values() if v.get("status") == "COMPLETED"]
        failed = [v for v in pdfs.values() if v.get("status") == "FAILED"]
        pending = [v for v in pdfs.values() if v.get("status") in ("PENDING", "PROCESSING")]
        tot_inr = sum(float(v.get("cost_inr") or 0.0) for v in completed)
        tot_in = sum(int(v.get("tokens_in") or 0) for v in completed)
        tot_dec = sum(int(v.get("decisions_tokens_in") or 0) for v in completed)
        self.state["updated_at"] = _now_iso()
        self.state["summary"] = {
            "total_pdfs": len(pdfs),
            "completed": len(completed),
            "pending": len(pending),
            "failed": len(failed),
            "progress_pct": round(len(completed) / len(pdfs) * 100, 2) if pdfs else 0.0,
            "total_cost_inr": round(tot_inr, 2),
            "avg_cost_inr": round(tot_inr / len(completed), 2) if completed else 0.0,
            "total_flash_tokens_in": tot_in,
            "total_decisions_tokens_in": tot_dec,
        }

    def _flush_atomic(self) -> None:
        self._recompute_summary()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def sync_discovered(self, tasks: list[dict[str, str]], output_root: Path, out_suffix: str) -> None:
        """Register discovered PDFs & auto-mark any whose Tier 1 `.xlsx` already exists on Drive."""
        pdfs = self.state["pdfs"]
        for t in tasks:
            key = t["key"]
            out_dir = output_root / t["company"] / t["fy_short"]
            out_xlsx = out_dir / f"{Path(t['pdf_path']).stem}{out_suffix}.xlsx"
            out_json = out_dir / f"{Path(t['pdf_path']).stem}{out_suffix}.json"

            entry = pdfs.get(key)
            if entry is None:
                entry = {
                    "company": t["company"],
                    "fy_short": t["fy_short"],
                    "fy_full": t["fy_full"],
                    "pdf_path": t["pdf_path"],
                    "output_xlsx": str(out_xlsx),
                    "output_json": str(out_json),
                    "status": "PENDING",
                    "attempts": 0,
                    "cost_inr": 0.0,
                    "elapsed_s": 0.0,
                    "cons_found": 0,
                    "std_found": 0,
                    "tokens_in": 0,
                    "decisions_tokens_in": 0,
                    "error": None,
                    "updated_at": _now_iso(),
                }
                pdfs[key] = entry
            else:
                # Reset stale PROCESSING entries from a previous Colab crash back to PENDING
                if entry.get("status") == "PROCESSING":
                    entry["status"] = "PENDING"
                entry["output_xlsx"] = str(out_xlsx)
                entry["output_json"] = str(out_json)

            # Double-check filesystem: if .xlsx already exists, mark COMPLETED
            if out_xlsx.exists() and entry.get("status") != "COMPLETED":
                entry["status"] = "COMPLETED"
                entry["error"] = None
                entry["updated_at"] = _now_iso()

        self._flush_atomic()

    async def update(self, key: str, **fields: Any) -> dict[str, Any]:
        async with self._lock:
            entry = self.state["pdfs"][key]
            entry.update(fields)
            entry["updated_at"] = _now_iso()
            self._flush_atomic()
            return dict(self.state["summary"])

    def get_completed_entries_for_company(self, company: str) -> list[tuple[str, Path]]:
        out = []
        for v in self.state["pdfs"].values():
            if v.get("company") == company and v.get("status") == "COMPLETED":
                out.append((v["fy_short"], Path(v["output_xlsx"])))
        return out

    def get_all_completed_entries(self) -> list[tuple[str, str, Path]]:
        out = []
        for v in self.state["pdfs"].values():
            if v.get("status") == "COMPLETED":
                out.append((v["company"], v["fy_short"], Path(v["output_xlsx"])))
        return out

    def is_company_complete(self, company: str) -> bool:
        comp_items = [v for v in self.state["pdfs"].values() if v.get("company") == company]
        return bool(comp_items) and all(v.get("status") == "COMPLETED" for v in comp_items)


async def run_phase(args: argparse.Namespace) -> None:
    data_dir = Path(args.data_dir).resolve()
    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    if not data_dir.is_dir():
        print(f"ERROR: --data-dir does not exist: {data_dir}")
        sys.exit(1)

    companies, tasks = discover_pdfs(data_dir, args.company_start, args.company_limit)
    if not tasks:
        print(f"No PDFs discovered under {data_dir} (start={args.company_start}, limit={args.company_limit}).")
        return

    ledger_path = output_dir / f"phase_progress_{args.phase}.json"
    ledger = JsonProgressLedger(ledger_path, args.phase, str(data_dir), str(output_dir))
    ledger.sync_discovered(tasks, output_dir, args.out_suffix)

    s = ledger.state["summary"]
    print("=" * 76)
    print(f"POC3 COLAB PHASE RUNNER  |  Phase: {args.phase}")
    print(f"Data Dir:    {data_dir}")
    print(f"Output Dir:  {output_dir}")
    print(f"Progress DB: {ledger_path}")
    print(f"Companies:   {len(companies)} (idx {args.company_start}..{args.company_start + len(companies) - 1})")
    print(f"PDFs:        {s['total_pdfs']} total | {s['completed']} already done | {s['pending']} pending | {s['failed']} failed")
    print(f"Pipeline:    model={args.model} | L0={args.l0_prescreen} | L2={args.l2_mode} | workers={args.workers} | conc={args.concurrency}")
    print("=" * 76, flush=True)

    # Build work queue
    queue: asyncio.Queue[dict[str, str]] = asyncio.Queue()
    for t in tasks:
        entry = ledger.state["pdfs"][t["key"]]
        st = entry.get("status")
        if st == "COMPLETED" and not args.force:
            continue
        if st == "FAILED" and not args.retry_failed and entry.get("attempts", 0) >= args.max_retries:
            continue
        queue.put_nowait(t)

    if queue.empty():
        print("All PDFs in this phase are already COMPLETED! Refreshing Master Sheets...")
        cons_p, std_p = build_global_master_sheets(ledger.get_all_completed_entries(), output_dir)
        print(f"Master Sheets ready:\n  - {cons_p}\n  - {std_p}")
        return

    merge_lock = asyncio.Lock()
    rate_cooldown_until = 0.0
    completed_since_merge = 0
    built_companies: set[str] = set()

    async def worker(wid: int) -> None:
        nonlocal rate_cooldown_until, completed_since_merge
        while True:
            try:
                t = queue.get_nowait()
            except asyncio.QueueEmpty:
                break

            # Honor adaptive 429 cooldown if triggered by any worker
            now = time.time()
            if rate_cooldown_until > now:
                wait_s = rate_cooldown_until - now
                print(f"[W{wid}] Adaptive rate-limit cooldown: pausing {wait_s:.1f}s...", flush=True)
                await asyncio.sleep(wait_s)

            key = t["key"]
            entry = ledger.state["pdfs"][key]
            out_xlsx = Path(entry["output_xlsx"])
            out_json = Path(entry["output_json"])
            out_xlsx.parent.mkdir(parents=True, exist_ok=True)

            attempts = entry.get("attempts", 0) + 1
            await ledger.update(key, status="PROCESSING", attempts=attempts)

            t0 = time.time()
            try:
                doc_paths = derive_paths(
                    Path(t["pdf_path"]),
                    company_name=t["company"],
                    year_stem=t["year_stem"],
                )
                result = await run_extraction(
                    doc_paths,
                    model=args.model,
                    concurrency=args.concurrency,
                    l2_mode=args.l2_mode,
                    decisions_confidence_threshold=args.decisions_threshold,
                    l0_prescreen=args.l0_prescreen,
                    l0_threshold=args.l0_threshold,
                    progress_callback=(print if args.verbose else (lambda _msg: None)),
                )

                # Atomic write Tier 1 Excel + JSON
                tmp_xlsx = out_xlsx.with_suffix(".xlsx.tmp")
                export_to_excel(result, tmp_xlsx)
                os.replace(tmp_xlsx, out_xlsx)

                tmp_json = out_json.with_suffix(".json.tmp")
                tmp_json.write_text(
                    json.dumps(
                        {
                            "company": result.company_display,
                            "fy_year": result.fy_year,
                            "model": result.model,
                            "totals": result.totals,
                            "finalized_consolidated_metrics": result.finalized_consolidated_metrics,
                            "finalized_standalone_metrics": result.finalized_standalone_metrics,
                            "harvested_candidates": result.harvested_candidates,
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                os.replace(tmp_json, out_json)

                elapsed = round(time.time() - t0, 1)
                tot = result.totals
                summary = await ledger.update(
                    key,
                    status="COMPLETED",
                    cost_inr=tot.get("total_cost_inr", 0.0),
                    elapsed_s=elapsed,
                    cons_found=tot.get("metrics_found_cons", 0),
                    std_found=tot.get("metrics_found_std", 0),
                    tokens_in=tot.get("tokens_in", 0),
                    decisions_tokens_in=tot.get("decisions_tokens_in", 0),
                    error=None,
                )
                print(
                    f"[{summary['completed']}/{summary['total_pdfs']} | {summary['progress_pct']:5.1f}%] "
                    f"[W{wid}] OK  {t['company']} ({t['fy_short']}) | "
                    f"Cons={tot.get('metrics_found_cons', 0)} Std={tot.get('metrics_found_std', 0)} | "
                    f"L0={tot.get('l0_shortlisted_metrics', 37)}/37 | "
                    f"₹{tot.get('total_cost_inr', 0.0):.2f} | {elapsed:.1f}s | "
                    f"PhaseTotal=₹{summary['total_cost_inr']:,.2f}",
                    flush=True,
                )

                # Tier 2: Build Per-Company Megasheet once all years for this company finish
                async with merge_lock:
                    comp = t["company"]
                    if comp not in built_companies and ledger.is_company_complete(comp):
                        mega_path = output_dir / comp / f"{comp}_Megasheet.xlsx"
                        build_company_megasheet(comp, ledger.get_completed_entries_for_company(comp), mega_path)
                        built_companies.add(comp)
                        print(f"    -> Tier 2 Megasheet updated: {mega_path.name}", flush=True)

                    # Tier 3: Periodically update Global Master Sheets
                    completed_since_merge += 1
                    if args.merge_every > 0 and completed_since_merge >= args.merge_every:
                        completed_since_merge = 0
                        cons_p, std_p = build_global_master_sheets(ledger.get_all_completed_entries(), output_dir)
                        print(f"    -> Tier 3 Master Sheets synced ({summary['completed']} PDFs): {cons_p.name}, {std_p.name}", flush=True)

            except Exception as e:
                err_str = str(e)
                elapsed = round(time.time() - t0, 1)
                if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                    rate_cooldown_until = max(rate_cooldown_until, time.time() + 30.0)
                summary = await ledger.update(
                    key,
                    status="FAILED",
                    elapsed_s=elapsed,
                    error=err_str[:500],
                )
                print(
                    f"[{summary['completed']}/{summary['total_pdfs']} | FAIL] "
                    f"[W{wid}] ERR {t['company']} ({t['fy_short']}) after {elapsed:.1f}s: {err_str[:140]}",
                    flush=True,
                )
            finally:
                queue.task_done()

    await asyncio.gather(*(worker(i + 1) for i in range(args.workers)))

    # Final Tier 3 Master Sheet build at end of run
    print("\nBuilding final Tier 3 Global Master Sheets...", flush=True)
    cons_p, std_p = build_global_master_sheets(ledger.get_all_completed_entries(), output_dir)
    final_s = ledger.state["summary"]
    print("=" * 76)
    print(f"PHASE {args.phase} RUN FINISHED")
    print(f"  Completed:     {final_s['completed']} / {final_s['total_pdfs']} ({final_s['progress_pct']}%)")
    print(f"  Failed:        {final_s['failed']}")
    print(f"  Total Spend:   ₹{final_s['total_cost_inr']:,.2f} (Avg ₹{final_s['avg_cost_inr']:.2f}/PDF)")
    print(f"  Progress JSON: {ledger_path}")
    print(f"  Master Cons:   {cons_p}")
    print(f"  Master Std:    {std_p}")
    print("=" * 76, flush=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Crash-resumable Colab/Drive Phased Runner for POC3.")
    parser.add_argument("--data-dir", required=True, help="Root folder containing Company folders on Drive")
    parser.add_argument("--output-dir", required=True, help="Output folder on Drive for excels, progress JSON & Master Sheets")
    parser.add_argument("--phase", default="phase_1", help="Phase tag (e.g. phase_1, phase_2)")
    parser.add_argument("--company-start", type=int, default=0, help="0-based company start index (Phase 1: 0, Phase 2: 150)")
    parser.add_argument("--company-limit", type=int, default=None, help="Number of companies in this phase (Phase 1: 150, Phase 2: omit)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Gemini extraction model")
    parser.add_argument("--workers", type=int, default=2, help="Concurrent PDFs in parallel (default: 2, safe for Colab)")
    parser.add_argument("--concurrency", type=int, default=4, help="Concurrent metric calls per PDF (default: 4)")
    parser.add_argument("--l0-prescreen", action="store_true", help="Enable Layer 0 Decisions API pre-screening")
    parser.add_argument("--l0-threshold", type=float, default=0.15, help="Layer 0 probability threshold (default: 0.15)")
    parser.add_argument("--l2-mode", choices=["flash", "decisions", "hybrid"], default="hybrid", help="Layer 2 mode (default: hybrid)")
    parser.add_argument("--decisions-threshold", type=float, default=0.85, help="Hybrid L2 escalation threshold (default: 0.85)")
    parser.add_argument("--out-suffix", default="_POC3", help="Per-PDF output suffix (default: _POC3)")
    parser.add_argument("--merge-every", type=int, default=25, help="Rebuild global Master Sheets every N completed PDFs (default: 25)")
    parser.add_argument("--max-retries", type=int, default=2, help="Max attempts per PDF before skipping without --retry-failed")
    parser.add_argument("--retry-failed", action="store_true", help="Retry previously FAILED PDFs")
    parser.add_argument("--force", action="store_true", help="Reprocess even if already COMPLETED")
    parser.add_argument("--verbose", action="store_true", help="Print full per-PDF internal extractor logs")
    return parser.parse_args()


if __name__ == "__main__":
    asyncio.run(run_phase(parse_args()))
