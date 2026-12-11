#!/usr/bin/env python3
"""
Ultra-Simple, Crash-Resumable Phased Scale Runner for Google Colab & Drive (POC3).

Built-in finalized 2-Layer Fixed Hybrid Architecture (no mode flags needed):
  Layer 1: Flash-Lite Exhaustive Candidate Harvesting (all 37 metrics, cached PDF)
  Layer 2: Hybrid Decisions API Verification (cloud page slicing + P < 0.85 Flash-Lite escalation)
           + Deterministic Post-Processing Accounting Firewalls

In-Place Google Drive Directory Layout (`--dir <ROOT_DIR>`):
  <ROOT_DIR>/
  ├── LIVE_PROGRESS.txt                       # Live visual progress bar, throughput, ETA & recent completions
  ├── progress_log.json                       # Human-readable atomic JSON tracker (client-safe, zero cost fields)
  ├── final_extractions_consolidated.xlsx     # Tier 3 Global Master (Phase 1 + Phase 2 seamlessly merged)
  ├── final_extractions_standalone.xlsx       # Tier 3 Global Master (Phase 1 + Phase 2 seamlessly merged)
  └── <Company Name>/
      ├── <Company Name>_Megasheet.xlsx       # Tier 2 Per-Company Megasheet
      ├── 13.pdf                              # Source PDF (filename = year -> FY13 / March 31, 2013)
      ├── 13_POC3.xlsx                        # Tier 1 Per-PDF Excel (saved right beside 13.pdf)
      └── 13_POC3.json                        # Tier 1 Per-PDF JSON audit trail (client-safe)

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

# Finalized 2-Layer Fixed Hybrid Production Settings
OUT_SUFFIX = "_POC3"
L2_ESCALATION_THRESHOLD = 0.85
CONCURRENCY_PER_PDF = 6
MERGE_EVERY_N_PDFS = 25
MAX_RETRIES_PER_PDF = 2
PDF_TIMEOUT_SECONDS = 1200.0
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
    """Client-safe atomic tracker (`progress_log.json` + `LIVE_PROGRESS.txt`) + optional private cost log."""

    def __init__(self, root_dir: Path, private_log_dir: Path | None = None):
        self.root_dir = root_dir.resolve()
        self.path = self.root_dir / "progress_log.json"
        self.live_txt_path = self.root_dir / "LIVE_PROGRESS.txt"
        self._lock = asyncio.Lock()
        self.session_started_at = time.time()
        self.session_completed = 0

        self.private_log_path: Path | None = None
        if private_log_dir is not None:
            cand = private_log_dir.resolve()
            if not cand.is_relative_to(self.root_dir):
                cand.mkdir(parents=True, exist_ok=True)
                self.private_log_path = cand / "private_cost_log.json"

        self._private_costs: dict[str, dict[str, Any]] = self._load_private_costs()
        self.state: dict[str, Any] = self._load_or_init()

    def _load_private_costs(self) -> dict[str, dict[str, Any]]:
        if self.private_log_path and self.private_log_path.exists():
            try:
                data = json.loads(self.private_log_path.read_text(encoding="utf-8"))
                return dict(data.get("pdfs", {}))
            except Exception:
                return {}
        return {}

    def _flush_private_costs_atomic(self) -> None:
        if self.private_log_path is None:
            return
        tot = sum(float(v.get("inr") or 0.0) for v in self._private_costs.values())
        n = len(self._private_costs)
        payload = {
            "updated_at": _now_iso(),
            "completed_count": n,
            "total_api_spend_inr": round(tot, 2),
            "avg_api_spend_inr": round(tot / n, 2) if n else 0.0,
            "pdfs": self._private_costs,
        }
        tmp = self.private_log_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.private_log_path)

    def _scrub_legacy_costs(self, state: dict[str, Any]) -> None:
        summary = state.get("summary")
        if isinstance(summary, dict):
            for k in list(summary.keys()):
                if any(tok in k.lower() for tok in ("cost", "inr", "usd")):
                    summary.pop(k, None)
        pdfs = state.get("pdfs")
        if isinstance(pdfs, dict):
            for entry in pdfs.values():
                if isinstance(entry, dict):
                    for k in list(entry.keys()):
                        if any(tok in k.lower() for tok in ("cost", "inr", "usd")):
                            entry.pop(k, None)

    def _load_or_init(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                self._scrub_legacy_costs(loaded)
                loaded.setdefault("recent_completed", [])
                return loaded
            except Exception as e:
                print(f"[WARNING] Corrupt progress_log.json ({e}); backing up and recreating...")
                self.path.rename(self.path.with_suffix(".corrupt.bak"))
        return {
            "root_dir": str(self.root_dir),
            "pipeline": "2-Layer Fixed Hybrid (L1 Flash-Lite 37 Metrics + L2 Hybrid Decisions/Flash + Deterministic Firewalls)",
            "updated_at": _now_iso(),
            "last_completed": None,
            "recent_completed": [],
            "summary": {},
            "pdfs": {},
        }

    def total_private_spend_inr(self) -> float:
        return round(sum(float(v.get("inr") or 0.0) for v in self._private_costs.values()), 2)

    def _recompute_summary(self) -> None:
        pdfs = self.state["pdfs"]
        completed = [v for v in pdfs.values() if v.get("status") == "COMPLETED"]
        failed = [v for v in pdfs.values() if v.get("status") == "FAILED"]
        pending = [v for v in pdfs.values() if v.get("status") in ("PENDING", "PROCESSING")]

        comp_statuses: dict[str, list[str]] = {}
        for v in pdfs.values():
            comp_statuses.setdefault(v["company"], []).append(v.get("status", "PENDING"))
        companies_done = sum(1 for sts in comp_statuses.values() if sts and all(s == "COMPLETED" for s in sts))

        self.state["updated_at"] = _now_iso()
        self.state["summary"] = {
            "total_registered_pdfs": len(pdfs),
            "completed": len(completed),
            "pending": len(pending),
            "failed": len(failed),
            "progress_pct": round(len(completed) / len(pdfs) * 100, 2) if pdfs else 0.0,
            "companies_completed": companies_done,
            "companies_total": len(comp_statuses),
        }

    def _write_live_progress_atomic(self) -> None:
        s = self.state["summary"]
        total = s.get("total_registered_pdfs", 0)
        done = s.get("completed", 0)
        pending = s.get("pending", 0)
        failed = s.get("failed", 0)
        pct = s.get("progress_pct", 0.0)
        c_done = s.get("companies_completed", 0)
        c_tot = s.get("companies_total", 0)

        bar_w = 30
        filled = int(round(bar_w * (done / total))) if total else 0
        bar = "█" * filled + "░" * (bar_w - filled)

        if pending == 0 and total > 0:
            rate_str = "Completed!"
            eta_str = "0h 00m"
        elif self.session_completed > 0:
            elapsed_s = max(1.0, time.time() - self.session_started_at)
            rate_hr = (self.session_completed / elapsed_s) * 3600.0
            eta_hrs = pending / rate_hr if rate_hr > 0 else 0.0
            eta_h = int(eta_hrs)
            eta_m = int(round((eta_hrs - eta_h) * 60))
            if eta_m >= 60:
                eta_h += 1
                eta_m = 0
            rate_str = f"{rate_hr:.1f} PDFs/hr"
            eta_str = f"{eta_h}h {eta_m:02d}m"
        else:
            rate_str = "Warming up..."
            eta_str = "Calculating..."

        last_done = self.state.get("last_completed")
        last_line = (
            f"{last_done['company']} ({last_done['fy']}) at {last_done['at']}"
            if last_done
            else "None yet"
        )

        lines = [
            "=" * 68,
            "POC3 FINANCIAL EXTRACTION — LIVE PROGRESS",
            "=" * 68,
            f"Updated (UTC) : {self.state['updated_at']}",
            f"Progress      : [{bar}] {done} / {total} ({pct:.2f}%)",
            f"Status Counts : Completed={done} | Pending={pending} | Failed={failed}",
            f"Companies     : {c_done} / {c_tot} fully completed",
            f"Throughput    : {rate_str} | Est. Remaining: {eta_str}",
            f"Last Completed: {last_line}",
            "",
            "Recent Completed (Last 10):",
        ]
        recent = self.state.get("recent_completed") or []
        if recent:
            for item in recent:
                lines.append(f"  - {item['company']} ({item['fy']}) | {item.get('elapsed_s', 0.0):.1f}s | {item['at']}")
        else:
            lines.append("  (none in log yet)")

        failed_entries = [v for v in self.state["pdfs"].values() if v.get("status") == "FAILED"]
        if failed_entries:
            lines.append("")
            lines.append(f"Failed PDFs ({len(failed_entries)} total, showing up to 20):")
            for fv in failed_entries[:20]:
                lines.append(f"  - {fv['company']} ({fv['fy_short']}): {str(fv.get('error') or '')[:100]}")

        lines.append("=" * 68)
        tmp_txt = self.root_dir / "LIVE_PROGRESS.txt.tmp"
        with open(tmp_txt, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_txt, self.live_txt_path)

    def _flush_atomic(self) -> None:
        self._scrub_legacy_costs(self.state)
        self._recompute_summary()
        tmp = self.path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        self._write_live_progress_atomic()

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

    async def mark(
        self,
        key: str,
        *,
        set_last_completed: bool = False,
        private_cost_inr: float | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        async with self._lock:
            entry = self.state["pdfs"][key]
            for k in list(fields.keys()):
                if any(tok in k.lower() for tok in ("cost", "inr", "usd")):
                    fields.pop(k, None)
            entry.update(fields)
            entry["updated_at"] = _now_iso()
            if private_cost_inr is not None:
                self._private_costs[key] = {"inr": round(float(private_cost_inr), 2), "at": entry["updated_at"]}
                self._flush_private_costs_atomic()
            if set_last_completed:
                self.session_completed += 1
                item_meta = {
                    "company": entry["company"],
                    "fy": entry["fy_short"],
                    "pdf": key,
                    "elapsed_s": entry.get("elapsed_s", 0.0),
                    "at": entry["updated_at"],
                }
                self.state["last_completed"] = {
                    "company": item_meta["company"],
                    "fy": item_meta["fy"],
                    "pdf": key,
                    "at": item_meta["at"],
                }
                recent = self.state.setdefault("recent_completed", [])
                recent.insert(0, item_meta)
                self.state["recent_completed"] = recent[:10]
            self._flush_atomic()
            return dict(self.state["summary"])

    def get_company_completed(self, company: str) -> list[tuple[str, Path]]:
        return [
            (v["fy_short"], Path(v["output_xlsx"]))
            for v in self.state["pdfs"].values()
            if v.get("company") == company and v.get("status") == "COMPLETED" and Path(v["output_xlsx"]).exists()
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


def _sanitize_totals_for_client(totals: dict[str, Any]) -> dict[str, Any]:
    """Strip internal API cost / currency fields before writing JSON files inside shared Drive folders."""
    return {
        k: v
        for k, v in (totals or {}).items()
        if not any(tok in k.lower() for tok in ("cost", "inr", "usd"))
    }


def resolve_private_log_dir(root_dir: Path, raw_dir: str | None) -> Path | None:
    """Resolve private cost log directory ONLY if it sits strictly outside `root_dir`."""
    cand: Path | None = None
    if raw_dir:
        cand = Path(raw_dir).resolve()
    elif Path("/content/drive/MyDrive").is_dir():
        cand = Path("/content/drive/MyDrive/POC3_Private_Cost_Log").resolve()
    if cand is None or cand.is_relative_to(root_dir.resolve()):
        return None
    return cand


def _ensure_missing_megasheets(ledger: ProgressLedger, root_dir: Path, built_companies: set[str]) -> int:
    """Rebuild Tier 2 Megasheets for any 100%-completed company whose Megasheet is missing (e.g., crash right before build)."""
    rebuilt = 0
    companies = sorted({v["company"] for v in ledger.state["pdfs"].values()})
    for comp in companies:
        if not ledger.is_company_complete(comp):
            continue
        mega_path = root_dir / comp / f"{comp}_Megasheet.xlsx"
        if mega_path.exists():
            built_companies.add(comp)
            continue
        if comp not in built_companies:
            completed_files = ledger.get_company_completed(comp)
            if completed_files:
                build_company_megasheet(comp, completed_files, mega_path)
                built_companies.add(comp)
                rebuilt += 1
                print(f"    -> [Resume Check] Built missing Tier 2 Megasheet: {comp}/{mega_path.name}", flush=True)
    return rebuilt


async def run_phase(args: argparse.Namespace) -> None:
    root_dir = Path(args.dir).resolve()
    if not root_dir.is_dir():
        print(f"ERROR: Directory not found: {root_dir}")
        sys.exit(1)

    companies, tasks = discover_phase_pdfs(root_dir, args.phase, args.phase_1_companies)
    if not tasks:
        print(f"No PDFs found for Phase {args.phase} under {root_dir}.")
        return

    private_log_dir = resolve_private_log_dir(root_dir, getattr(args, "private_log_dir", None))
    ledger = ProgressLedger(root_dir, private_log_dir=private_log_dir)
    ledger.sync_tasks(tasks)
    built_companies: set[str] = set()
    _ensure_missing_megasheets(ledger, root_dir, built_companies)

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
    print(f"POC3 SCALE RUNNER  |  Phase {args.phase}  |  2-Layer Fixed Hybrid (L1 37 Metrics + Hybrid L2)")
    print(f"Root Dir:    {root_dir}")
    print(f"Progress:    {ledger.path.name} + {ledger.live_txt_path.name}")
    print(f"PrivateLog:  {ledger.private_log_path if ledger.private_log_path else 'Console-only (outside shared Drive)'}")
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

    def _is_billing_abort(err_s: str) -> bool:
        low = err_s.lower()
        return (
            ("402" in low and "prepayment" in low)
            or "monthly spending cap" in low
            or "spending cap" in low
            or "spend limit" in low
            or "exceeded its monthly" in low
        )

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
                if _is_billing_abort(err_s):
                    abort_402 = True
                    print(f"[ABORT BILLING/CAP] AI Studio credit/spend-cap limit hit during pre-upload ({err_s[:140]}) — pausing cleanly!", flush=True)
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
                        l0_prescreen=False,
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
                            "totals": _sanitize_totals_for_client(result.totals),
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
                pdf_cost_inr = float(tot.get("total_cost_inr", 0.0) or 0.0)
                summary = await ledger.mark(
                    key,
                    set_last_completed=True,
                    private_cost_inr=pdf_cost_inr,
                    status="COMPLETED",
                    elapsed_s=elapsed,
                    cons_found=tot.get("metrics_found_cons", 0),
                    std_found=tot.get("metrics_found_std", 0),
                    error=None,
                )
                print(
                    f"[{summary['completed']}/{summary['total_registered_pdfs']} | {summary['progress_pct']:5.1f}%] "
                    f"[W{wid}] OK  {t['company']} ({t['fy_short']}) | "
                    f"Cons={tot.get('metrics_found_cons', 0)} Std={tot.get('metrics_found_std', 0)} | "
                    f"L2Esc={tot.get('l2_escalated_slots', 0)} | "
                    f"₹{pdf_cost_inr:.2f} | {elapsed:.1f}s | "
                    f"SessionSpend=₹{ledger.total_private_spend_inr():,.2f}",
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
                if _is_billing_abort(err_str):
                    abort_402 = True
                    await ledger.mark(key, status="PENDING", attempts=max(0, attempts - 1), error=None)
                    print(f"[ABORT BILLING/CAP] AI Studio credit/spend-cap limit hit ({err_str[:140]}) — pausing cleanly so you can adjust limits/credits and --resume!", flush=True)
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

    # Ensure any completed company missing its Tier 2 Megasheet gets built + refresh Tier 3 Global Masters
    _ensure_missing_megasheets(ledger, root_dir, built_companies)
    print("\nRefreshing Global Master Sheets (all completed PDFs across phases)...", flush=True)
    c_p, s_p = build_global_master_sheets(ledger.get_all_completed_global(), root_dir)
    fs = ledger.state["summary"]
    print("=" * 76)
    print(f"PHASE {args.phase} RUN FINISHED")
    print(f"  Completed:     {fs['completed']} / {fs['total_registered_pdfs']} ({fs['progress_pct']}%)")
    print(f"  Failed:        {fs['failed']}")
    print(f"  Session Spend: ₹{ledger.total_private_spend_inr():,.2f} (private console/log only)")
    print(f"  Live Progress: {ledger.live_txt_path}")
    print(f"  Progress Log:  {ledger.path}")
    print(f"  Master Cons:   {c_p}")
    print(f"  Master Std:    {s_p}")
    print("=" * 76, flush=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Simple, crash-resumable Colab/Drive runner for POC3 (2-Layer Fixed Hybrid).")
    parser.add_argument("--dir", required=True, help="Root folder on Drive containing Company folders (outputs saved in-place)")
    parser.add_argument("--phase", type=int, choices=[1, 2], default=1, help="Phase 1 (first 150 companies) or Phase 2 (remaining)")
    parser.add_argument("--resume", action="store_true", help="Resume from progress_log.json (also automatic by default)")
    parser.add_argument("--retry-failed", action="store_true", help="Retry PDFs previously marked FAILED")
    parser.add_argument("--phase-1-companies", type=int, default=150, help="Company split between Phase 1 and Phase 2 (default: 150)")
    parser.add_argument("--workers", type=int, default=4, help="Parallel PDFs at once (default: 4)")
    parser.add_argument("--private-log-dir", default="", help="Optional private folder OUTSIDE --dir for private API spend ledger")
    return parser.parse_args()


if __name__ == "__main__":
    asyncio.run(run_phase(parse_args()))
