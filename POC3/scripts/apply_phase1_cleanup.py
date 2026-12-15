#!/usr/bin/env python3
"""
Apply Part A (100% Pure-JSON, ZERO PyMuPDF, Rs.0 API cost) cleanup & recovery across
POC3 JSON outputs on Google Drive and atomically rebuild Tier 1, Tier 2, and Tier 3
Excel deliverables.

Usage:
  # Read-only scan (prints per-rule counts & sample changes; writes nothing in --dir)
  python POC3/scripts/apply_phase1_cleanup.py \
    --dir "/content/drive/MyDrive/Complete Annual Reports" \
    --dry-run \
    --report-dir "/content/drive/MyDrive/POC3_Private_Cost_Log"

  # Live apply (backs up originals outside --dir, updates JSON/XLSX + Megasheets + Masters)
  python POC3/scripts/apply_phase1_cleanup.py \
    --dir "/content/drive/MyDrive/Complete Annual Reports" \
    --apply \
    --backup-dir "/content/drive/MyDrive/POC3_Private_Cost_Log/backups" \
    --report-dir "/content/drive/MyDrive/POC3_Private_Cost_Log"
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from POC3.core.cleanup import _extract_fy_short, apply_pure_json_cleanup
from POC3.export.excel_export import export_to_excel
from POC3.export.master_builder import build_company_megasheet, build_global_master_sheets


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _discover_json_files(root_dir: Path, pattern: str) -> list[Path]:
    """Find `<root_dir>/<company>/<file>` matching `pattern` (never recursing deeper or reading root files)."""
    files: list[Path] = []
    for sub in sorted(root_dir.iterdir()):
        if not sub.is_dir() or sub.name.startswith("."):
            continue
        for jf in sorted(sub.glob(pattern)):
            if jf.is_file() and jf.name != "manifest.json":
                files.append(jf)
    return files


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_name(f"{path.name}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _rebuild_tier1_xlsx_atomic(cleaned: dict[str, Any], out_xlsx: Path) -> None:
    cons = cleaned.get("finalized_consolidated_metrics", [])
    std = cleaned.get("finalized_standalone_metrics", [])
    cons_cov = {m["metric_target"]: (m.get("final_value") is not None) for m in cons}
    std_cov = {m["metric_target"]: (m.get("final_value") is not None) for m in std}
    ns = SimpleNamespace(
        company_display=cleaned.get("company") or out_xlsx.parent.name,
        fy_year=cleaned.get("fy_year") or "",
        model=cleaned.get("model") or "",
        totals=cleaned.get("totals") or {},
        finalized_consolidated_metrics=cons,
        finalized_standalone_metrics=std,
        harvested_candidates=cleaned.get("harvested_candidates") or {},
        consolidated_coverage=cons_cov,
        standalone_coverage=std_cov,
    )
    tmp_xlsx = out_xlsx.with_name(f"{out_xlsx.name}.tmp")
    export_to_excel(ns, tmp_xlsx)
    os.replace(tmp_xlsx, out_xlsx)


def _derive_fy_short_for_json(jf: Path, raw: dict[str, Any]) -> str:
    stem = jf.stem
    m = re.match(r"^(\d+)_POC3$", stem)
    if m:
        digits = m.group(1)
        return f"FY{digits[-2:]}"
    return _extract_fy_short(str(raw.get("fy_year") or ""), stem)


def _build_backup_tar(
    backup_dir: Path,
    root_dir: Path,
    files_to_backup: list[Path],
) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    tar_path = backup_dir / f"phase1_pre_partA_{ts}.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        for p in files_to_backup:
            if not p.exists():
                continue
            try:
                arcname = str(p.relative_to(root_dir))
            except ValueError:
                arcname = p.name
            tf.add(p, arcname=arcname)
    return tar_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Apply Part A pure-JSON cleanup across Phase 1 POC3 deliverables.")
    parser.add_argument("--dir", required=True, help="Root directory containing <Company>/<YY>_POC3.json files")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Scan JSONs and report proposed changes without writing")
    mode.add_argument("--apply", action="store_true", help="Back up originals and write cleaned JSON/XLSX + Megasheets + Masters")
    parser.add_argument("--backup-dir", default=None, help="Directory outside --dir for .tar.gz backups (required with --apply)")
    parser.add_argument("--report-dir", default=None, help="Optional directory to save phase1_partA_cleanup_report.json")
    parser.add_argument("--pattern", default="*_POC3.json", help="Glob inside each company subfolder (default: *_POC3.json)")
    args = parser.parse_args()

    root_dir = Path(args.dir).resolve()
    if not root_dir.is_dir():
        raise SystemExit(f"ERROR: --dir does not exist: {root_dir}")

    backup_dir: Path | None = None
    if args.apply:
        if not args.backup_dir:
            raise SystemExit("ERROR: --backup-dir is required with --apply.")
        backup_dir = Path(args.backup_dir).resolve()
        if backup_dir == root_dir or backup_dir.is_relative_to(root_dir):
            raise SystemExit(f"ERROR: --backup-dir ({backup_dir}) MUST be outside --dir ({root_dir})!")

    report_dir: Path | None = None
    if args.report_dir:
        report_dir = Path(args.report_dir).resolve()
        if report_dir == root_dir or report_dir.is_relative_to(root_dir):
            raise SystemExit(f"ERROR: --report-dir ({report_dir}) MUST be outside --dir ({root_dir})!")

    t0 = time.time()
    json_files = _discover_json_files(root_dir, args.pattern)
    print(f"[Part A] Discovered {len(json_files)} JSON files under {root_dir} (pattern={args.pattern!r})", flush=True)

    progress_path = root_dir / "progress_log.json"
    progress_data: dict[str, Any] | None = None
    if progress_path.exists():
        progress_data = json.loads(progress_path.read_text(encoding="utf-8"))
        summary = progress_data.get("summary") or {}
        print(
            f"[Part A] progress_log.json: completed={summary.get('completed')} / "
            f"registered={summary.get('total_registered_pdfs')} | companies={summary.get('companies_completed')}/{summary.get('companies_total')}",
            flush=True,
        )

    parse_errors: list[dict[str, str]] = []
    rule_counts: dict[str, int] = {}
    all_changes: list[dict[str, Any]] = []
    modified_records: list[tuple[Path, dict[str, Any], list[dict[str, Any]]]] = []
    company_entries: dict[str, list[tuple[str, Path]]] = {}
    all_completed_global: list[tuple[str, str, Path]] = []

    for idx, jf in enumerate(json_files, 1):
        company = jf.parent.name
        try:
            raw = json.loads(jf.read_text(encoding="utf-8"))
        except Exception as exc:
            parse_errors.append({"file": str(jf), "error": repr(exc)})
            continue

        cleaned, changes, _ = apply_pure_json_cleanup(raw, stem=jf.stem)
        fy_short = _derive_fy_short_for_json(jf, raw)
        out_xlsx = jf.with_suffix(".xlsx")
        if out_xlsx.exists() or args.apply:
            company_entries.setdefault(company, []).append((fy_short, out_xlsx))
            all_completed_global.append((company, fy_short, out_xlsx))

        if changes:
            modified_records.append((jf, cleaned, changes))
            for ch in changes:
                rule_counts[ch["rule"]] = rule_counts.get(ch["rule"], 0) + 1
                all_changes.append({
                    "company": company,
                    "fy_short": fy_short,
                    "json_file": str(jf.relative_to(root_dir)),
                    **ch,
                })

        if idx % 250 == 0:
            print(f"  ... scanned {idx}/{len(json_files)} JSONs ({len(modified_records)} files modified so far)", flush=True)

    dirty_companies = sorted({jf.parent.name for jf, _, _ in modified_records})

    print("\n" + "=" * 72, flush=True)
    print(f"PART A SCAN SUMMARY ({'APPLY' if args.apply else 'DRY-RUN'})", flush=True)
    print("=" * 72, flush=True)
    print(f"JSON files scanned  : {len(json_files)}", flush=True)
    print(f"Parse errors        : {len(parse_errors)}", flush=True)
    print(f"Files with changes  : {len(modified_records)} ({len(dirty_companies)} companies affected)", flush=True)
    print(f"Total slot changes  : {len(all_changes)}", flush=True)
    for r, cnt in sorted(rule_counts.items()):
        print(f"  - {r}: {cnt}", flush=True)

    # Show up to 5 samples per rule
    if all_changes:
        print("\nSample changes per rule (up to 5 each):", flush=True)
        for r in sorted(rule_counts):
            samples = [c for c in all_changes if c["rule"] == r][:5]
            for s in samples:
                print(
                    f"  * [{r}] {s['company']} ({s['fy_short']}) {s['scope']} {s['metric']}: "
                    f"{s['before']!r} -> {s['after']!r} ({s['detail']})",
                    flush=True,
                )

    report_payload: dict[str, Any] = {
        "generated_at": _now_iso(),
        "mode": "apply" if args.apply else "dry-run",
        "root_dir": str(root_dir),
        "files_scanned": len(json_files),
        "parse_errors": parse_errors,
        "files_modified": len(modified_records),
        "dirty_companies_count": len(dirty_companies),
        "total_slot_changes": len(all_changes),
        "rule_counts": rule_counts,
        "changes": all_changes,
    }

    if parse_errors:
        print("\n[WARNING] Parse errors detected:", flush=True)
        for pe in parse_errors[:10]:
            print(f"  - {pe}", flush=True)

    if args.apply:
        if parse_errors:
            raise SystemExit(f"ABORTING --apply due to {len(parse_errors)} JSON parse error(s).")

        assert backup_dir is not None
        files_to_backup: list[Path] = []
        for jf, _, _ in modified_records:
            files_to_backup.append(jf)
            xp = jf.with_suffix(".xlsx")
            if xp.exists():
                files_to_backup.append(xp)
        for comp in dirty_companies:
            mp = root_dir / comp / f"{comp}_Megasheet.xlsx"
            if mp.exists():
                files_to_backup.append(mp)
        for global_p in (
            progress_path,
            root_dir / "final_extractions_consolidated.xlsx",
            root_dir / "final_extractions_standalone.xlsx",
        ):
            if global_p.exists():
                files_to_backup.append(global_p)

        print(f"\n[Part A] Backing up {len(files_to_backup)} existing file(s) before mutation...", flush=True)
        tar_path = _build_backup_tar(backup_dir, root_dir, files_to_backup)
        report_payload["backup_tar"] = str(tar_path)
        print(f"[Part A] Backup written: {tar_path} ({tar_path.stat().st_size:,} bytes)", flush=True)

        # 1. Update modified JSONs and Tier 1 _POC3.xlsx atomically
        for i, (jf, cleaned, _) in enumerate(modified_records, 1):
            _write_json_atomic(jf, cleaned)
            _rebuild_tier1_xlsx_atomic(cleaned, jf.with_suffix(".xlsx"))
            if i % 50 == 0 or i == len(modified_records):
                print(f"  -> Updated Tier 1 JSON+XLSX: {i}/{len(modified_records)}", flush=True)

        # 2. Rebuild Tier 2 Megasheets for dirty companies ONLY if Megasheet already exists (or company complete)
        rebuilt_megasheets = 0
        for comp in dirty_companies:
            mega_path = root_dir / comp / f"{comp}_Megasheet.xlsx"
            entries = company_entries.get(comp, [])
            if entries:
                build_company_megasheet(comp, entries, mega_path)
                rebuilt_megasheets += 1
        print(f"  -> Rebuilt {rebuilt_megasheets} Tier 2 Company Megasheet(s).", flush=True)

        # 3. Rebuild Tier 3 Global Master Sheets
        c_path, s_path = build_global_master_sheets(all_completed_global, root_dir)
        print(
            f"  -> Rebuilt Tier 3 Global Master Sheets ({len(all_completed_global)} PDFs): "
            f"{c_path.name}, {s_path.name}",
            flush=True,
        )

        # 4. Update progress_log.json cons_found / std_found for modified entries cleanly
        if progress_data is not None and isinstance(progress_data.get("pdfs"), dict):
            updated_entries = 0
            by_rel_json = {}
            for jf, cleaned, _ in modified_records:
                tot = cleaned.get("totals") or {}
                by_rel_json[str(jf.relative_to(root_dir))] = (
                    int(tot.get("metrics_found_cons", 0)),
                    int(tot.get("metrics_found_std", 0)),
                )
            for p_entry in progress_data["pdfs"].values():
                if not isinstance(p_entry, dict):
                    continue
                for k in list(p_entry.keys()):
                    if any(tok in k.lower() for tok in ("cost", "inr", "usd")):
                        p_entry.pop(k, None)
                out_json_str = str(p_entry.get("output_json") or "")
                rel_match = None
                if out_json_str:
                    rel_match = next(
                        (rk for rk in by_rel_json if out_json_str.endswith("/" + rk) or out_json_str == rk),
                        None,
                    )
                if rel_match is not None:
                    c_cnt, s_cnt = by_rel_json[rel_match]
                    p_entry["cons_found"] = c_cnt
                    p_entry["std_found"] = s_cnt
                    p_entry["updated_at"] = _now_iso()
                    updated_entries += 1
            progress_data["updated_at"] = _now_iso()
            _write_json_atomic(progress_path, progress_data)
            print(f"  -> Updated {updated_entries} entry counts in progress_log.json.", flush=True)

        report_payload["rebuilt_megasheets"] = rebuilt_megasheets
        report_payload["global_master_pdfs"] = len(all_completed_global)

    elapsed_s = round(time.time() - t0, 2)
    report_payload["elapsed_seconds"] = elapsed_s

    if report_dir is not None:
        report_dir.mkdir(parents=True, exist_ok=True)
        rep_path = report_dir / "phase1_partA_cleanup_report.json"
        _write_json_atomic(rep_path, report_payload)
        print(f"\n[Part A] Report saved: {rep_path} (elapsed={elapsed_s:.1f}s)", flush=True)


if __name__ == "__main__":
    main()
