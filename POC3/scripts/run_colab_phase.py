#!/usr/bin/env python3
"""
Ultra-Simple, Crash-Resumable Phased Scale Runner for Google Colab & Drive (POC3).

Built-in finalized 3-Layer Architecture (no mode flags needed):
  Layer 0: Decisions API Presence Pre-Screen (`gemini-decision-1`, P >= 0.15 + 2 CARO)
  Layer 1: Flash-Lite Exhaustive Candidate Harvesting (cached, shortlisted metrics only)
  Layer 2: Hybrid Decisions API Verification (cloud page slicing + P < 0.85 Flash escalation)

In-Place Google Drive Directory Layout (`--dir <ROOT_DIR>`):
  <ROOT_DIR>/
  ├── progress_log.json                       # Human-readable atomic JSON tracker (shows last completed company/year)
  ├── final_extractions_consolidated.xlsx     # Tier 3 Global Master (Phase 1 + Phase 2 seamlessly merged)
  ├── final_extractions_standalone.xlsx       # Tier 3 Global Master (Phase 1 + Phase 2 seamlessly merged)
  └── <Company Name>/
      ├── <Company Name>_Megasheet.xlsx       # Tier 2 Per-Company Megasheet
      ├── 13.pdf                              # Source PDF (filename = year -> FY13 / March 31, 2013)
      ├── 13_POC3.xlsx                        # Tier 1 Per-PDF Excel (saved right beside 13.pdf)
      └── 13_POC3.json                        # Tier 1 Per-PDF JSON audit trail

Simple Usage:
  # Phase 1 (first 150 companies)
  python POC3/scripts/run_colab_phase.py --dir "/content/drive/MyDrive/Annual_Reports" --phase 1

  # Resume Phase 1 after Colab disconnect (picks up right after last completed company/year)
  python POC3/scripts/run_colab_phase.py --dir "/content/drive/MyDrive/Annual_Reports" --phase 1 --resume

  # Phase 2 (remaining companies 150..end; merges seamlessly into the same Global Master Sheets)
  python POC3/scripts/run_colab_phase.py --dir "/content/drive/MyDrive/Annual_Reports" --phase 2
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

from POC3.core.extractor import DEFAULT_MODEL, _wait_for_active, run_extraction
from POC3.core.gemini_client import make_sync_client
from POC3.export.excel_export import export_to_excel
from POC3.export.master_builder import build_company_megasheet, build_global_master_sheets
from POC3.pipeline.paths import derive_paths, normalize_fy_label

# Finalized 3-Layer Production Settings
OUT_SUFFIX = "_POC3"
L0_THRESHOLD = 0.12
L2_ESCALATION_THRESHOLD = 0.85
CONCURRENCY_PER_PDF = 6
MERGE_EVERY_N_PDFS = 25
MAX_RETRIES_PER_PDF = 2
PDF_TIMEOUT_SECONDS = 720.0
PREUPLOAD_MAX_SIZE_MB = 29.5  # Only pre-upload single-file PDFs below extractor's 30 MB compression threshold


def _is_non_retryable_pdf_error(err_str: str) -> bool:
    low = err_str.lower()
    return any(
        kw in low
        for kw in (
            "could not be decoded",
            "malformed",
            "password",
            "encrypted",
            "invalid pdf",
            "non-retryable http 400",
        )
    )


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _extract_year_stem(filename_stem: str) -> str:
    """Extract year from PDF filename stem (e.g., '13' -> '13', '2023' -> '2023', 'FY24' -> '24')."""
    m4 = re.search(r"(20\d{2})", filename_stem)
    if m4:
        return m4.group(1)
    m2 = re.search(r"(?:FY\s*|_)(\d{2})\b|^(\d{2})$", filename_stem, re.IGNORECASE)
    if m2:
        return m2.group(1) or m2.group(2)
    digits = re.sub(r"\D", "", filename_stem)
    return digits[-2:] if digits else filename_stem


def discover_phase_pdfs(
    root_dir: Path,
    phase: int,
    phase_1_companies: int = 150,
) -> tuple[list[str], list[dict[str, str]]]:
    """
    Discover company folders under `root_dir` and return PDFs for the requested phase:
      - phase 1: companies[0 : phase_1_companies]
      - phase 2: companies[phase_1_companies :]
    PDF filename is treated as the year (e.g., `13.pdf` -> FY13 / March 31, 2013).
    """
    all_company_dirs = sorted(
        [d for d in root_dir.iterdir() if d.is_dir() and not d.name.startswith(".")],
        key=lambda p: p.name.lower(),
    )
    if phase == 1:
        selected_dirs = all_company_dirs[:phase_1_companies]
    else:
        selected_dirs = all_company_dirs[phase_1_companies:]

    companies: list[str] = []
    tasks: list[dict[str, str]] = []

    for comp_dir in selected_dirs:
        company = comp_dir.name
        companies.append(company)

        # Find PDFs inside company folder (supports direct `13.pdf` as well as nested `2013/13.pdf`)
        pdfs = sorted(
            [
                p for p in comp_dir.rglob("*.pdf")
                if not p.name.endswith("_audit_pages.pdf")
                and "_chunk" not in p.name
                and "_audit_subset" not in p.name
                and not any(part.startswith(".") for part in p.relative_to(comp_dir).parts)
            ],
            key=lambda p: p.name.lower(),
        )
        for pdf in pdfs:
            year_stem = _extract_year_stem(pdf.stem)
            fy_short = f"FY{year_stem[-2:]}" if year_stem.isdigit() else year_stem
            rel_key = str(pdf.relative_to(root_dir)).replace("\\", "/")
            tasks.append({
                "key": rel_key,
                "company": company,
                "phase": f"phase_{phase}",
                "year_stem": year_stem,
                "fy_short": fy_short,
                "fy_full": normalize_fy_label(year_stem),
                "pdf_path": str(pdf),
                # Tier 1 outputs saved right beside the PDF!
                "output_xlsx": str(pdf.parent / f"{pdf.stem}{OUT_SUFFIX}.xlsx"),
                "output_json": str(pdf.parent / f"{pdf.stem}{OUT_SUFFIX}.json"),
            })

    return companies, tasks


class ProgressLedger:
    """Single human-readable, crash-safe JSON log stored at `<ROOT_DIR>/progress_log.json`."""

    def __init__(self, root_dir: Path):
        self.root_dir = root_dir
        self.path = root_dir / "progress_log.json"
        self._lock = asyncio.Lock()
        self.state: dict[str, Any] = self._load_or_init()

    def _load_or_init(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                return json.loads(self.path.read_text(encoding="utf-8"))
            except Exception as e:
                print(f"[WARNING] Corrupt progress_log.json ({e}); backing up and recreating...")
                self.path.rename(self.path.with_suffix(".corrupt.bak"))
        return {
            "root_dir": str(self.root_dir),
            "pipeline": "3-Layer Hybrid (L0 Decisions + L1 Flash-Lite + L2 Hybrid Decisions)",
            "updated_at": _now_iso(),
            "last_completed": None,
            "summary": {},
            "pdfs": {},
        }

    def _recompute_summary(self) -> None:
        pdfs = self.state["pdfs"]
        completed = [v for v in pdfs.values() if v.get("status") == "COMPLETED"]
        failed = [v for v in pdfs.values() if v.get("status") == "FAILED"]
        pending = [v for v in pdfs.values() if v.get("status") in ("PENDING", "PROCESSING")]
        tot_inr = sum(float(v.get("cost_inr") or 0.0) for v in completed)
        self.state["updated_at"] = _now_iso()
        self.state["summary"] = {
            "total_registered_pdfs": len(pdfs),
            "completed": len(completed),
            "pending": len(pending),
            "failed": len(failed),
            "progress_pct": round(len(completed) / len(pdfs) * 100, 2) if pdfs else 0.0,
            "total_cost_inr": round(tot_inr, 2),
            "avg_cost_inr": round(tot_inr / len(completed), 2) if completed else 0.0,
        }

    def _flush_atomic(self) -> None:
        self._recompute_summary()
        tmp = self.path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def sync_tasks(self, tasks: list[dict[str, str]]) -> None:
        pdfs = self.state["pdfs"]
        for t in tasks:
            key = t["key"]
            out_xlsx = Path(t["output_xlsx"])
            entry = pdfs.get(key)
            if entry is None:
                entry = {
                    "company": t["company"],
                    "fy_short": t["fy_short"],
                    "fy_full": t["fy_full"],
                    "phase": t["phase"],
                    "pdf_path": t["pdf_path"],
                    "output_xlsx": t["output_xlsx"],
                    "output_json": t["output_json"],
                    "status": "PENDING",
                    "attempts": 0,
                    "cost_inr": 0.0,
                    "elapsed_s": 0.0,
                    "cons_found": 0,
                    "std_found": 0,
                    "error": None,
                    "updated_at": _now_iso(),
                }
                pdfs[key] = entry
            else:
                # Any PDF stuck in PROCESSING from a previous Colab crash resets to PENDING
                if entry.get("status") == "PROCESSING":
                    entry["status"] = "PENDING"
                entry["output_xlsx"] = t["output_xlsx"]
                entry["output_json"] = t["output_json"]

            # Filesystem truth: if Tier 1 `_POC3.xlsx` already exists beside the PDF, mark COMPLETED
            if out_xlsx.exists() and entry.get("status") != "COMPLETED":
                entry["status"] = "COMPLETED"
                entry["error"] = None
                entry["updated_at"] = _now_iso()

        self._flush_atomic()

    async def mark(self, key: str, *, set_last_completed: bool = False, **fields: Any) -> dict[str, Any]:
        async with self._lock:
            entry = self.state["pdfs"][key]
            entry.update(fields)
            entry["updated_at"] = _now_iso()
            if set_last_completed:
                self.state["last_completed"] = {
                    "company": entry["company"],
                    "fy": entry["fy_short"],
                    "pdf": key,
                    "at": entry["updated_at"],
                }
            self._flush_atomic()
            return dict(self.state["summary"])

    def get_company_completed(self, company: str) -> list[tuple[str, Path]]:
        return [
            (v["fy_short"], Path(v["output_xlsx"]))
            for v in self.state["pdfs"].values()
            if v.get("company") == company and v.get("status") == "COMPLETED"
        ]

    def is_company_complete(self, company: str) -> bool:
        items = [v for v in self.state["pdfs"].values() if v.get("company") == company]
        return bool(items) and all(v.get("status") == "COMPLETED" for v in items)

    def get_all_completed_global(self) -> list[tuple[str, str, Path]]:
        """Return ALL completed PDFs across BOTH Phase 1 and Phase 2 for Global Master Sheets."""
        return [
            (v["company"], v["fy_short"], Path(v["output_xlsx"]))
            for v in self.state["pdfs"].values()
            if v.get("status") == "COMPLETED" and Path(v["output_xlsx"]).exists()
        ]


async def run_phase(args: argparse.Namespace) -> None:
    root_dir = Path(args.dir).resolve()
    if not root_dir.is_dir():
        print(f"ERROR: Directory not found: {root_dir}")
        sys.exit(1)

    companies, tasks = discover_phase_pdfs(root_dir, args.phase, args.phase_1_companies)
    if not tasks:
        print(f"No PDFs found for Phase {args.phase} under {root_dir}.")
        return

    ledger = ProgressLedger(root_dir)
    ledger.sync_tasks(tasks)

    # Filter queue for this phase
    queue: asyncio.Queue[dict[str, str]] = asyncio.Queue()
    phase_done = 0
    phase_failed = 0
    for t in tasks:
        entry = ledger.state["pdfs"][t["key"]]
        st = entry.get("status")
        if st == "COMPLETED":
            phase_done += 1
            continue
        if st == "FAILED" and not args.retry_failed and entry.get("attempts", 0) >= MAX_RETRIES_PER_PDF:
            phase_failed += 1
            continue
        queue.put_nowait(t)

    last_done = ledger.state.get("last_completed")
    print("=" * 76)
    print(f"POC3 SCALE RUNNER  |  Phase {args.phase}  |  3-Layer Hybrid (L0 + L1 + Hybrid L2)")
    print(f"Root Dir:    {root_dir}")
    print(f"Progress:    {ledger.path.name}")
    print(f"Companies:   {len(companies)} in Phase {args.phase} | PDFs: {len(tasks)} total ({phase_done} done, {queue.qsize()} to run, {phase_failed} skipped-failed)")
    if last_done:
        print(f"Last Saved:  {last_done['company']} ({last_done['fy']}) at {last_done['at']}")
        print(f"Action:      Resuming right from the next pending PDF...")
    print("=" * 76, flush=True)

    if queue.empty():
        print(f"Phase {args.phase} is already 100% COMPLETED! Refreshing Global Master Sheets...")
        c_p, s_p = build_global_master_sheets(ledger.get_all_completed_global(), root_dir)
        print(f"Global Master Sheets ready:\n  - {c_p}\n  - {s_p}")
        return

    merge_lock = asyncio.Lock()
    rate_cooldown_until = 0.0
    abort_402 = False
    completed_since_merge = 0
    built_companies: set[str] = set()

    # Free Gemini Files API Pre-Upload Producer Buffer (keeps next `workers + 2` PDFs uploaded & ACTIVE)
    ready_queue: asyncio.Queue[tuple[dict[str, str], Any | None] | None] = asyncio.Queue(
        maxsize=max(2, args.workers + 2)
    )
    retry_tasks: list[dict[str, str]] = []
    retry_lock = asyncio.Lock()

    def _upload_and_wait_sync(pdf_path_str: str):
        client = make_sync_client()
        up = client.files.upload(file=pdf_path_str)
        return _wait_for_active(client, up)

    def _delete_file_safe_sync(file_obj: Any) -> None:
        if file_obj is None:
            return
        try:
            make_sync_client().files.delete(name=file_obj.name)
        except Exception:
            pass

    async def preupload_producer() -> None:
        """Continuously pre-uploads upcoming PDFs (<=29.5 MB) to Gemini Files API so workers never wait on upload."""
        nonlocal abort_402
        while not abort_402:
            t: dict[str, str] | None = None
            if not queue.empty():
                t = queue.get_nowait()
            else:
                async with retry_lock:
                    if retry_tasks:
                        t = retry_tasks.pop(0)
            if t is None:
                break

            pre_file = None
            try:
                p = Path(t["pdf_path"])
                size_mb = p.stat().st_size / (1024 * 1024)
                if size_mb <= PREUPLOAD_MAX_SIZE_MB:
                    pre_file = await asyncio.wait_for(
                        asyncio.to_thread(_upload_and_wait_sync, str(p)),
                        timeout=150.0,
                    )
            except Exception as e:
                err_s = str(e)
                if "402" in err_s and "prepayment" in err_s.lower():
                    abort_402 = True
                    print("[ABORT 402] AI Studio prepayment credits depleted during pre-upload — pausing cleanly!", flush=True)
                    break
                # Fall back to normal in-worker upload if pre-upload hiccupped
                pre_file = None

            if abort_402:
                await asyncio.to_thread(_delete_file_safe_sync, pre_file)
                break
            await ready_queue.put((t, pre_file))

        # Signal all workers to exit
        for _ in range(args.workers):
            await ready_queue.put(None)

    async def worker(wid: int) -> None:
        nonlocal rate_cooldown_until, abort_402, completed_since_merge
        while True:
            item = await ready_queue.get()
            if item is None:
                ready_queue.task_done()
                break

            t, pre_file = item
            if abort_402:
                await asyncio.to_thread(_delete_file_safe_sync, pre_file)
                ready_queue.task_done()
                continue

            now = time.time()
            if rate_cooldown_until > now:
                wait_s = rate_cooldown_until - now
                print(f"[W{wid}] Rate-limit cooldown: pausing {wait_s:.1f}s...", flush=True)
                await asyncio.sleep(wait_s)
            if abort_402:
                await asyncio.to_thread(_delete_file_safe_sync, pre_file)
                ready_queue.task_done()
                continue

            key = t["key"]
            entry = ledger.state["pdfs"][key]
            out_xlsx = Path(t["output_xlsx"])
            out_json = Path(t["output_json"])

            attempts = entry.get("attempts", 0) + 1
            await ledger.mark(key, status="PROCESSING", attempts=attempts)

            t0 = time.time()
            try:
                doc_paths = derive_paths(
                    Path(t["pdf_path"]),
                    company_name=t["company"],
                    year_stem=t["year_stem"],
                )
                result = await asyncio.wait_for(
                    run_extraction(
                        doc_paths,
                        model=DEFAULT_MODEL,
                        concurrency=CONCURRENCY_PER_PDF,
                        l2_mode="hybrid",
                        decisions_confidence_threshold=L2_ESCALATION_THRESHOLD,
                        l0_prescreen=True,
                        l0_threshold=L0_THRESHOLD,
                        preuploaded_file=pre_file,
                        progress_callback=(lambda _msg: None),
                    ),
                    timeout=PDF_TIMEOUT_SECONDS,
                )

                # Atomic Tier 1 writes right beside the PDF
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
                summary = await ledger.mark(
                    key,
                    set_last_completed=True,
                    status="COMPLETED",
                    cost_inr=tot.get("total_cost_inr", 0.0),
                    elapsed_s=elapsed,
                    cons_found=tot.get("metrics_found_cons", 0),
                    std_found=tot.get("metrics_found_std", 0),
                    error=None,
                )
                print(
                    f"[{summary['completed']}/{summary['total_registered_pdfs']} | {summary['progress_pct']:5.1f}%] "
                    f"[W{wid}] OK  {t['company']} ({t['fy_short']}) | "
                    f"Cons={tot.get('metrics_found_cons', 0)} Std={tot.get('metrics_found_std', 0)} | "
                    f"L0={tot.get('l0_shortlisted_metrics', 37)}/37 | "
                    f"₹{tot.get('total_cost_inr', 0.0):.2f} | {elapsed:.1f}s | "
                    f"TotalSpend=₹{summary['total_cost_inr']:,.2f}",
                    flush=True,
                )

                # Tier 2 (Per-Company Megasheet) + Tier 3 (Global Master Sheets across Phase 1 + 2)
                async with merge_lock:
                    comp = t["company"]
                    if comp not in built_companies and ledger.is_company_complete(comp):
                        mega_path = root_dir / comp / f"{comp}_Megasheet.xlsx"
                        build_company_megasheet(comp, ledger.get_company_completed(comp), mega_path)
                        built_companies.add(comp)
                        print(f"    -> Tier 2 Megasheet saved: {comp}/{mega_path.name}", flush=True)

                    completed_since_merge += 1
                    if completed_since_merge >= MERGE_EVERY_N_PDFS:
                        completed_since_merge = 0
                        c_p, s_p = build_global_master_sheets(ledger.get_all_completed_global(), root_dir)
                        print(f"    -> Tier 3 Global Master Sheets updated ({summary['completed']} PDFs): {c_p.name}, {s_p.name}", flush=True)

            except Exception as e:
                err_str = repr(e) if not str(e) else str(e)
                elapsed = round(time.time() - t0, 1)
                if "402" in err_str and "prepayment" in err_str.lower():
                    abort_402 = True
                    await ledger.mark(key, status="PENDING", attempts=max(0, attempts - 1), error=None)
                    print("[ABORT 402] AI Studio prepayment credits depleted — pausing cleanly so you can top up and --resume!", flush=True)
                elif not _is_non_retryable_pdf_error(err_str) and attempts < MAX_RETRIES_PER_PDF:
                    if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                        rate_cooldown_until = max(rate_cooldown_until, time.time() + 30.0)
                    await ledger.mark(key, status="PENDING", elapsed_s=elapsed, error=f"Retry {attempts}/{MAX_RETRIES_PER_PDF}: {err_str[:240]}")
                    async with retry_lock:
                        retry_tasks.append(t)
                    print(
                        f"[RETRY {attempts}/{MAX_RETRIES_PER_PDF}] [W{wid}] {t['company']} ({t['fy_short']}) "
                        f"failed after {elapsed:.1f}s ({err_str[:100]}) -> re-queued automatically.",
                        flush=True,
                    )
                else:
                    summary = await ledger.mark(key, status="FAILED", elapsed_s=elapsed, error=err_str[:500])
                    print(
                        f"[{summary['completed']}/{summary['total_registered_pdfs']} | FAIL] "
                        f"[W{wid}] ERR {t['company']} ({t['fy_short']}) after {elapsed:.1f}s: {err_str[:140]}",
                        flush=True,
                    )
            finally:
                ready_queue.task_done()

    # Run producer + workers; if retries were queued after producer exited, run a second pass cleanly
    await asyncio.gather(preupload_producer(), *(worker(i + 1) for i in range(args.workers)))
    if retry_tasks and not abort_402:
        print(f"\nRunning automatic retry pass for {len(retry_tasks)} transient-failure PDF(s)...", flush=True)
        for rt in retry_tasks:
            queue.put_nowait(rt)
        retry_tasks.clear()
        await asyncio.gather(preupload_producer(), *(worker(i + 1) for i in range(args.workers)))

    # Drain any unused pre-uploaded files cleanly on abort
    while not ready_queue.empty():
        leftover = ready_queue.get_nowait()
        if leftover is not None:
            await asyncio.to_thread(_delete_file_safe_sync, leftover[1])
        ready_queue.task_done()

    # Final Global Master Sheet refresh (Phase 1 + Phase 2 combined!)
    print("\nRefreshing Global Master Sheets (all completed PDFs across phases)...", flush=True)
    c_p, s_p = build_global_master_sheets(ledger.get_all_completed_global(), root_dir)
    fs = ledger.state["summary"]
    print("=" * 76)
    print(f"PHASE {args.phase} RUN FINISHED")
    print(f"  Completed:     {fs['completed']} / {fs['total_registered_pdfs']} ({fs['progress_pct']}%)")
    print(f"  Failed:        {fs['failed']}")
    print(f"  Total Spend:   ₹{fs['total_cost_inr']:,.2f} (Avg ₹{fs['avg_cost_inr']:.2f}/PDF)")
    print(f"  Progress Log:  {ledger.path}")
    print(f"  Master Cons:   {c_p}")
    print(f"  Master Std:    {s_p}")
    print("=" * 76, flush=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Simple, crash-resumable Colab/Drive runner for POC3 (3-Layer Hybrid).")
    parser.add_argument("--dir", required=True, help="Root folder on Drive containing Company folders (outputs saved in-place)")
    parser.add_argument("--phase", type=int, choices=[1, 2], default=1, help="Phase 1 (first 150 companies) or Phase 2 (remaining)")
    parser.add_argument("--resume", action="store_true", help="Resume from progress_log.json (also automatic by default)")
    parser.add_argument("--retry-failed", action="store_true", help="Retry PDFs previously marked FAILED")
    parser.add_argument("--phase-1-companies", type=int, default=150, help="Company split between Phase 1 and Phase 2 (default: 150)")
    parser.add_argument("--workers", type=int, default=4, help="Parallel PDFs at once (default: 4)")
    return parser.parse_args()


if __name__ == "__main__":
    asyncio.run(run_phase(parse_args()))
