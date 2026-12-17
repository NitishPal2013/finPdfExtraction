#!/usr/bin/env python3
"""
Validate and atomically apply verified agent rescue patches (from Hark / Instinct)
across POC3 JSON deliverables and Tier 1/2/3 Excel workbooks.

Strictly 100% Pure-JSON (ZERO PyMuPDF / ZERO PDF file reads).

Usage:
  # Validate downloaded patch JSONs offline without touching Drive
  python POC3/scripts/apply_agent_patches.py \
    --patches-dir /path/to/scratch/agent_patches \
    --validate-only

  # Dry-run against Drive directory
  python POC3/scripts/apply_agent_patches.py \
    --dir "/content/drive/MyDrive/Complete Annual Reports" \
    --patches-dir "/content/drive/MyDrive/POC3_Private_Cost_Log/agent_patches" \
    --dry-run

  # Live atomic apply with backup + full Tier 1/2/3 Excel rebuild
  python POC3/scripts/apply_agent_patches.py \
    --dir "/content/drive/MyDrive/Complete Annual Reports" \
    --patches-dir "/content/drive/MyDrive/POC3_Private_Cost_Log/agent_patches" \
    --apply \
    --backup-dir "/content/drive/MyDrive/POC3_Private_Cost_Log/backups" \
    --report-dir "/content/drive/MyDrive/POC3_Private_Cost_Log" \
    --report-name agent_patch_apply_report.json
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

from POC3.core.cleanup import (
    _CARO_2016_YEARS,
    _PPOP_KW_RE,
    _PER_SHARE_RE,
    _extract_fy_short,
    _is_statutory_pbt_verbatim,
    _nums_equiv,
    apply_pure_json_cleanup,
)
from POC3.core.metrics import METRIC_NAMES
from POC3.export.excel_export import export_to_excel
from POC3.export.master_builder import build_company_megasheet, build_global_master_sheets

_VALID_ACTIONABLE_VERDICTS = frozenset(
    {"CONFIRMED_FN", "WRONG_VALUE_FIX", "WRONG_SCOPE_MOVE", "CONFIRMED_FALSE_POSITIVE"}
)
_GAAP_ADJ_BRIDGE_RE = re.compile(
    r"\b(gaap|ind[\s-]?as|ifrs|reconcil|transition|schedule[\s-]+ii|"
    r"accounting\s+standard|accounting\s+polic|restatement)\b",
    re.I,
)
_EVA_LABEL_RE = re.compile(r"\b(eva|economic\s+value\s+added)\b", re.I)
_SEGMENT_REJECT_CUES = (
    "segment metric",
    "not total consolidated",
    "only for the international business segment",
    "international business only",
    "division only",
    "segment-only",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_verified_value(raw_val: Any, metric_target: str) -> str | None:
    if raw_val is None:
        return None
    s = str(raw_val).strip()
    if not s or s.upper() in ("NONE", "NULL", "N/A"):
        return None

    low = s.lower()
    if metric_target == "Cash Loss Incurrence Status":
        if any(k in low for k in ("not_incurred", "not incurred", "no cash loss", "false", "nil", "no")):
            return "false"
        if any(k in low for k in ("incurred", "true", "yes")):
            return "true"
        return s

    if metric_target == "Cash Loss":
        if any(k in low for k in ("not_incurred", "not incurred", "no cash loss", "false", "nil")):
            return "NOT_INCURRED"

    # Strip leading currency symbols/labels like "₹", "Rs.", and trailing units like "cr"/"crores"/"mn"
    s = re.sub(r"^(?:₹|INR|Rs\.?)\s*", "", s, flags=re.I).strip()
    s = re.sub(r"\s+(?:crores?|cr\.?|mn|millions?|lakhs?|lacs?)$", "", s, flags=re.I).strip()
    return s or None


def validate_patch_record(rec: dict[str, Any]) -> tuple[str, dict[str, Any] | None, str]:
    """
    Validate a single agent patch record against all POC3 accounting & proof rules.
    Returns `(status, normalized_patch_or_none, reason)`:
      - status in {"ACCEPTED", "CONFIRMED_CORRECT", "SKIPPED_NULL", "SKIPPED_OVERSIZE", "REJECTED", "PDF_MISMATCH"}
    """
    verdict = str(rec.get("verdict") or "").strip().upper()
    notes = str(rec.get("notes") or "")
    company = str(rec.get("company") or "")
    fy_short = str(rec.get("fy_short") or "")

    is_pdf_mismatch = bool(
        not re.search(r"\b(?:no|not(?:\s+a)?)\s+(?:pdf_mismatch|file\s+mismatch)\b", notes, re.I)
        and re.search(r"(?:pdf_mismatch|file\s+mismatch|data\s+integrity\s+flag)", notes, re.I)
    )
    if is_pdf_mismatch and verdict != "CONFIRMED_FALSE_POSITIVE":
        return "PDF_MISMATCH", None, f"{company} ({fy_short}): {notes[:160]}"

    if verdict == "CONFIRMED_TRUE_NULL":
        return "SKIPPED_NULL", None, "verified true null"

    if verdict == "SKIPPED_OVERSIZE":
        return "SKIPPED_OVERSIZE", None, f"{company} ({fy_short}): oversized for agent ({notes[:120]})"

    metric = str(rec.get("metric_target") or "").strip()
    scope = str(rec.get("scope") or "").strip()

    if verdict == "CONFIRMED_CORRECT":
        if metric not in METRIC_NAMES:
            return "REJECTED", None, f"unknown metric_target {metric!r}"
        if scope not in ("Consolidated", "Standalone"):
            return "REJECTED", None, f"invalid scope {scope!r}"
        return "CONFIRMED_CORRECT", None, "verified correct"

    if verdict not in _VALID_ACTIONABLE_VERDICTS:
        return "REJECTED", None, f"unsupported verdict {verdict!r}"

    if metric not in METRIC_NAMES:
        return "REJECTED", None, f"unknown metric_target {metric!r}"

    if scope not in ("Consolidated", "Standalone"):
        return "REJECTED", None, f"invalid scope {scope!r}"

    if verdict == "CONFIRMED_FALSE_POSITIVE":
        sproof_fp = str(rec.get("scope_conviction_proof") or rec.get("proof") or "").strip()
        fp_reason = notes.strip() or sproof_fp
        if len(fp_reason) < 10:
            return "REJECTED", None, "CONFIRMED_FALSE_POSITIVE requires explanatory notes (>=10 chars)"
        pg_fp = rec.get("page_number")
        normalized_fp = {
            "company": company,
            "fy_short": fy_short,
            "pdf_file": str(rec.get("pdf_file") or ""),
            "scope": scope,
            "target_scope": None,
            "overwrite_target": False,
            "metric_target": metric,
            "verdict": verdict,
            "verified_value": None,
            "declared_unit": str(rec.get("declared_unit") or "Unstated"),
            "page_number": pg_fp if isinstance(pg_fp, int) and pg_fp >= 1 else None,
            "printed_page_number": rec.get("printed_page_number"),
            "table_or_section": str(rec.get("table_or_section") or rec.get("sec") or "").strip(),
            "verbatim_source_text": str(rec.get("verbatim_source_text") or rec.get("verb") or "").strip(),
            "page_verbatim_proof_above": rec.get("page_verbatim_proof_above"),
            "page_verbatim_proof_below": rec.get("page_verbatim_proof_below"),
            "scope_conviction_proof": sproof_fp,
            "notes": fp_reason,
            "pdf_is_standalone_only": bool(rec.get("pdf_is_standalone_only", False)),
            "is_pdf_mismatch": is_pdf_mismatch,
        }
        return "ACCEPTED", normalized_fp, "ok"

    target_scope = str(rec.get("target_scope") or "").strip()
    if target_scope:
        if verdict != "WRONG_SCOPE_MOVE":
            return "REJECTED", None, f"target_scope is only supported on WRONG_SCOPE_MOVE (got {verdict!r})"
        if target_scope not in ("Consolidated", "Standalone"):
            return "REJECTED", None, f"invalid target_scope {target_scope!r}"
        if target_scope == scope:
            return "REJECTED", None, f"target_scope matches source scope ({scope!r})"

    effective_scope = target_scope or scope

    norm_val = _clean_verified_value(rec.get("verified_value"), metric)
    if not norm_val:
        return "REJECTED", None, "missing/empty verified_value"

    pg = rec.get("page_number")
    if not isinstance(pg, int) or pg < 1:
        return "REJECTED", None, f"invalid page_number {pg!r}"

    verb = str(rec.get("verbatim_source_text") or rec.get("verb") or "").strip()
    if not verb:
        if metric == "Net Debt" and norm_val == "0" and re.search(r"net\s+debt.*(?:-|nil|zero)", notes, re.I):
            verb = notes[:200]
        else:
            return "REJECTED", None, "missing verbatim_source_text"

    sec = str(rec.get("table_or_section") or rec.get("sec") or "").strip()
    sproof = str(rec.get("scope_conviction_proof") or rec.get("proof") or "").strip()
    meta_lower = f"{notes}\n{sec}\n{sproof}".lower()

    # Enforce whole-company rule (never accept segment/geography/subsidiary-only figures in Consolidated)
    core_lower = f"{sec}\n{sproof}\n{verb}".lower()
    notes_lower = notes.lower()
    if effective_scope == "Consolidated":
        core_seg_hit = any(cue in core_lower for cue in _SEGMENT_REJECT_CUES)
        notes_seg_hit = any(cue in notes_lower for cue in _SEGMENT_REJECT_CUES) and not re.search(
            r"(are\s+segment-only|segment-only\s+and\s+rejected|no\s+segment-only|only\s+whole-company|company-level)",
            meta_lower,
        )
        if (core_seg_hit and "company-level" not in meta_lower) or notes_seg_hit:
            return "REJECTED", None, f"segment/sub-business metric rejected for Consolidated ({metric})"
    if metric == "Pre-sales" and effective_scope == "Consolidated" and (
        "highest ever in the history of gpl" in f"{verb} {notes}".lower() or "(gpl)" in sec.lower()
    ):
        return "REJECTED", None, f"subsidiary-only (GPL) Pre-sales rejected for {company} Consolidated"

    # Enforce CARO scope + CARO 2016 FY16-FY20 guard
    if metric in ("Cash Loss", "Cash Loss Incurrence Status"):
        if effective_scope == "Consolidated" and any(k in meta_lower for k in ("caro", "clause (xvii)", "auditor")):
            return "REJECTED", None, "CARO applies strictly to Standalone, never Consolidated"
        if _extract_fy_short(fy_short) in _CARO_2016_YEARS and "cash loss" not in verb.lower():
            return "REJECTED", None, f"{fy_short} is CARO 2016 without literal 'cash loss' verbatim"

    # Enforce statutory PBT, EBIT-in-EBITDA, non-bank PPOP, and per-share Cash EPS guards
    if "Margin" not in metric and metric in ("EBIT", "EBITDA", "Adjusted EBIT", "Adjusted EBITDA"):
        if _is_statutory_pbt_verbatim(verb):
            return "REJECTED", None, f"statutory PBT rejected for {metric}: {verb[:70]!r}"

    if metric in ("EBITDA", "Adjusted EBITDA"):
        has_ebitda_cue = bool(re.search(r"\b(ebitda|ebidta|pbitda|pbidt|pbdit|depreciation|amorti[sz]ation)\b", f"{verb} {sec}", re.I))
        if not has_ebitda_cue and (re.search(r"\boperating\s+profit\b", f"{verb} {sec}", re.I) or "ebit-level" in meta_lower):
            return "REJECTED", None, f"EBIT-level Operating Profit lacks EBITDA/D&A cue: {verb[:70]!r}"

    if metric == "PPOP" and not _PPOP_KW_RE.search(f"{verb} {sec}"):
        return "REJECTED", None, f"non-bank PPOP lacks Pre-Provision wording: {verb[:70]!r}"

    if metric == "Cash Earnings" and _PER_SHARE_RE.search(f"{verb} {sec}"):
        return "REJECTED", None, f"per-share Cash EPS rejected for aggregate Cash Earnings: {verb[:70]!r}"

    if metric == "GAAP One-time Adjustment" and not _GAAP_ADJ_BRIDGE_RE.search(f"{verb} {sec} {notes}"):
        return "REJECTED", None, f"routine P&L exceptional/tax line lacks GAAP/Ind AS reconciliation bridge: {verb[:70]!r}"

    if metric == "EVA" and not _EVA_LABEL_RE.search(f"{verb} {sec}"):
        return "REJECTED", None, f"missing explicit 'EVA'/'Economic Value Added' label: {verb[:70]!r}"

    normalized = {
        "company": company,
        "fy_short": fy_short,
        "pdf_file": str(rec.get("pdf_file") or ""),
        "scope": scope,
        "target_scope": target_scope or None,
        "overwrite_target": bool(rec.get("overwrite_target", False)),
        "metric_target": metric,
        "verdict": verdict,
        "verified_value": norm_val,
        "declared_unit": str(rec.get("declared_unit") or "Unstated"),
        "page_number": pg,
        "printed_page_number": rec.get("printed_page_number"),
        "table_or_section": sec,
        "verbatim_source_text": verb,
        "page_verbatim_proof_above": rec.get("page_verbatim_proof_above"),
        "page_verbatim_proof_below": rec.get("page_verbatim_proof_below"),
        "scope_conviction_proof": sproof,
        "notes": notes,
        "pdf_is_standalone_only": bool(rec.get("pdf_is_standalone_only", False)),
    }
    return "ACCEPTED", normalized, "ok"


def _load_patches(patches_dir: Path) -> list[tuple[str, dict[str, Any]]]:
    records: list[tuple[str, dict[str, Any]]] = []
    for pf in sorted(patches_dir.glob("*.json")):
        if pf.name == "MANIFEST.json":
            continue
        raw = json.loads(pf.read_text(encoding="utf-8"))
        items = raw if isinstance(raw, list) else raw.get("patches", raw.get("items", raw.get("records", [])))
        for item in items:
            if isinstance(item, dict):
                records.append((pf.name, item))
    return records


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


def _build_backup_tar(backup_dir: Path, root_dir: Path, files_to_backup: list[Path]) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    tar_path = backup_dir / f"phase1_pre_agent_patches_{ts}.tar.gz"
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


def _resolve_json_for_patch(root_dir: Path, p: dict[str, Any]) -> Path | None:
    comp = p["company"]
    fy_digits = re.sub(r"\D", "", p["fy_short"])
    if fy_digits:
        cand = root_dir / comp / f"{fy_digits[-2:]}_POC3.json"
        if cand.exists():
            return cand
    pdf_file = p.get("pdf_file") or ""
    if pdf_file.endswith(".pdf"):
        cand = root_dir / f"{pdf_file[:-4]}_POC3.json"
        if cand.exists():
            return cand
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate & apply verified Hark/Instinct patch JSONs across POC3 Drive deliverables.")
    parser.add_argument("--patches-dir", required=True, help="Directory containing <agent>_batch_*.json patch files")
    parser.add_argument("--dir", default=None, help="Root directory containing <Company>/<YY>_POC3.json files")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--validate-only", action="store_true", help="Offline QA check on patch JSONs only (no Drive dir required)")
    mode.add_argument("--dry-run", action="store_true", help="Simulate applying validated patches without writing")
    mode.add_argument("--apply", action="store_true", help="Back up originals and write patched JSON/XLSX + Megasheets + Masters")
    parser.add_argument("--backup-dir", default=None, help="Directory outside --dir for .tar.gz backups (required with --apply)")
    parser.add_argument("--report-dir", default=None, help="Optional directory to save patch apply JSON report")
    parser.add_argument(
        "--report-name",
        default="agent_patch_apply_report.json",
        help="Report filename inside --report-dir (default: agent_patch_apply_report.json)",
    )
    args = parser.parse_args()

    patches_dir = Path(args.patches_dir).resolve()
    if not patches_dir.is_dir():
        raise SystemExit(f"ERROR: --patches-dir does not exist: {patches_dir}")

    t0 = time.time()
    raw_records = _load_patches(patches_dir)
    standalone_only_pdfs: set[tuple[str, str]] = {
        (str(rec.get("company") or "").strip(), str(rec.get("fy_short") or "").strip())
        for _, rec in raw_records
        if rec.get("pdf_is_standalone_only") is True
    }
    accepted: list[tuple[str, dict[str, Any]]] = []
    rejected: list[dict[str, Any]] = []
    confirmed_correct = 0
    skipped_null = 0
    skipped_oversize: list[dict[str, Any]] = []
    pdf_mismatches: dict[tuple[str, str], str] = {}

    for src_file, rec in raw_records:
        status, norm, reason = validate_patch_record(rec)
        if status == "ACCEPTED" and norm is not None:
            accepted.append((src_file, norm))
            if norm.get("is_pdf_mismatch"):
                pdf_mismatches[(norm["company"], norm["fy_short"])] = (
                    f"{norm['company']} ({norm['fy_short']}): {norm['notes'][:160]}"
                )
        elif status == "CONFIRMED_CORRECT":
            comp_k = str(rec.get("company") or "").strip()
            fy_k = str(rec.get("fy_short") or "").strip()
            rec_scope = str(rec.get("scope") or "").strip()
            if rec_scope == "Consolidated" and (comp_k, fy_k) in standalone_only_pdfs:
                rejected.append({
                    "source_file": src_file,
                    "company": rec.get("company"),
                    "fy_short": rec.get("fy_short"),
                    "scope": rec.get("scope"),
                    "metric_target": rec.get("metric_target"),
                    "verified_value": rec.get("verified_value"),
                    "reason": "contradiction: Consolidated CONFIRMED_CORRECT on pdf_is_standalone_only=True PDF",
                })
            else:
                confirmed_correct += 1
        elif status == "SKIPPED_NULL":
            skipped_null += 1
        elif status == "SKIPPED_OVERSIZE":
            skipped_oversize.append({
                "source_file": src_file,
                "company": rec.get("company"),
                "fy_short": rec.get("fy_short"),
                "pdf_file": rec.get("pdf_file"),
                "scope": rec.get("scope"),
                "metric_target": rec.get("metric_target"),
                "notes": rec.get("notes"),
                "reason": reason,
            })
        elif status == "PDF_MISMATCH":
            skipped_null += 1
            pdf_mismatches[(str(rec.get("company") or ""), str(rec.get("fy_short") or ""))] = reason
        else:
            rejected.append({
                "source_file": src_file,
                "company": rec.get("company"),
                "fy_short": rec.get("fy_short"),
                "scope": rec.get("scope"),
                "metric_target": rec.get("metric_target"),
                "verified_value": rec.get("verified_value"),
                "reason": reason,
            })

    # Cross-record scale check: reject generic "Operating Profit" EBIT if accepted EBITDA in same scope equals EBIT * 10/100/1 (Lakhs<->Millions/Crores duplicate)
    ebitda_by_key: dict[tuple[str, str, str], str] = {
        (norm["company"], norm["fy_short"], norm["target_scope"] or norm["scope"]): norm["verified_value"]
        for _, norm in accepted
        if norm["metric_target"] == "EBITDA" and norm["verified_value"] is not None
    }
    filtered_accepted: list[tuple[str, dict[str, Any]]] = []
    for src_file, norm in accepted:
        eff_scope = norm["target_scope"] or norm["scope"]
        if (
            norm["metric_target"] == "EBIT"
            and norm["verified_value"] is not None
            and not re.search(r"\b(ebit|pbit|after\s+depreciation)\b", norm["verbatim_source_text"], re.I)
        ):
            eb_v = ebitda_by_key.get((norm["company"], norm["fy_short"], eff_scope))
            if eb_v is not None:
                from POC3.core.cleanup import _parse_num
                n_ebit, n_ebitda = _parse_num(norm["verified_value"]), _parse_num(eb_v)
                if n_ebit and n_ebitda and any(
                    abs(n_ebit * factor - n_ebitda) / max(abs(n_ebitda), 1e-9) <= 0.002
                    for factor in (1.0, 10.0, 0.1, 100.0, 0.01)
                ):
                    rejected.append({
                        "source_file": src_file,
                        "company": norm["company"],
                        "fy_short": norm["fy_short"],
                        "scope": eff_scope,
                        "metric_target": norm["metric_target"],
                        "verified_value": norm["verified_value"],
                        "reason": f"Operating Profit EBIT ({norm['verified_value']}) duplicates scaled EBITDA ({eb_v})",
                    })
                    continue
        filtered_accepted.append((src_file, norm))
    accepted = filtered_accepted

    print(f"[Agent Patches] Loaded {len(raw_records)} records from {patches_dir}", flush=True)
    print(f"  ACCEPTED         : {len(accepted)}", flush=True)
    print(f"  CONFIRMED_CORRECT: {confirmed_correct}", flush=True)
    print(f"  SKIPPED_NULL     : {skipped_null}", flush=True)
    print(f"  SKIPPED_OVERSIZE : {len(skipped_oversize)}", flush=True)
    print(f"  REJECTED         : {len(rejected)}", flush=True)
    print(f"  PDF_MISMATCH     : {len(pdf_mismatches)} file(s)", flush=True)
    for src_file, norm in accepted:
        if norm["verdict"] == "CONFIRMED_FALSE_POSITIVE":
            print(
                f"  x [{src_file}] {norm['company']} ({norm['fy_short']}) {norm['scope']:12s} "
                f"{norm['metric_target']:28s} -> CLEAR FP ({norm['notes'][:60]})",
                flush=True,
            )
        elif norm.get("target_scope"):
            print(
                f"  > [{src_file}] {norm['company']} ({norm['fy_short']}) {norm['scope']}->{norm['target_scope']} "
                f"{norm['metric_target']:28s} -> {norm['verified_value']!r} (p.{norm['page_number']})",
                flush=True,
            )
        else:
            print(
                f"  + [{src_file}] {norm['company']} ({norm['fy_short']}) {norm['scope']:12s} "
                f"{norm['metric_target']:28s} -> {norm['verified_value']!r} (p.{norm['page_number']})",
                flush=True,
            )
    for rej in rejected:
        print(
            f"  - REJECTED [{rej['source_file']}] {rej['company']} ({rej['fy_short']}) "
            f"{rej['scope']} {rej['metric_target']} val={rej['verified_value']!r} | {rej['reason']}",
            flush=True,
        )
    for (c, fy), detail in sorted(pdf_mismatches.items()):
        print(f"  ! PDF_MISMATCH: {detail}", flush=True)
    for ov in skipped_oversize:
        print(f"  ~ OVERSIZE [{ov['source_file']}] {ov['company']} ({ov['fy_short']}) {ov['scope']} {ov['metric_target']}: {ov['reason']}", flush=True)

    if args.validate_only:
        return

    if not args.dir:
        raise SystemExit("ERROR: --dir is required with --dry-run or --apply.")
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

    by_json: dict[Path, list[tuple[str, dict[str, Any]]]] = {}
    missing_targets: list[dict[str, Any]] = []
    for src_file, norm in accepted:
        jf = _resolve_json_for_patch(root_dir, norm)
        if jf is None:
            missing_targets.append(norm)
            continue
        by_json.setdefault(jf, []).append((src_file, norm))

    print(f"\nResolved {len(by_json)} target JSON file(s) under {root_dir} ({len(missing_targets)} missing paths).", flush=True)

    modified_jsons: list[tuple[Path, dict[str, Any]]] = []
    applied_changes: list[dict[str, Any]] = []
    for jf, plist in sorted(by_json.items()):
        raw = json.loads(jf.read_text(encoding="utf-8"))
        cons_map = {m["metric_target"]: m for m in raw.get("finalized_consolidated_metrics", [])}
        std_map = {m["metric_target"]: m for m in raw.get("finalized_standalone_metrics", [])}
        harvested = raw.setdefault("harvested_candidates", {})
        file_dirty = False

        agent_cleared_slots: set[tuple[str, str]] = set()
        agent_written_slots: set[tuple[str, str]] = set()
        patched_slots: set[tuple[str, str]] = {
            ((norm.get("target_scope") or norm["scope"]), norm["metric_target"])
            for _, norm in plist
        }
        for src_file, norm in plist:
            mname = norm["metric_target"]
            scope = norm["scope"]
            target_scope = norm.get("target_scope")
            target_item = cons_map.get(mname) if scope == "Consolidated" else std_map.get(mname)

            if norm["verdict"] == "CONFIRMED_FALSE_POSITIVE":
                agent_cleared_slots.add((scope, mname))
                if target_item is not None and target_item.get("final_value") is not None:
                    old_val = target_item.get("final_value")
                    target_item["final_value"] = None
                    target_item["winning_candidate"] = None
                    target_item["final_forensic_summary"] = (
                        f"Cleared by {src_file} (CONFIRMED_FALSE_POSITIVE): {norm['notes']}"
                    )
                    target_item.setdefault("rejection_audit_log", []).append(
                        f"[CLEARED AGENT FP ({src_file})]: {norm['notes'][:200]}"
                    )
                    file_dirty = True
                    applied_changes.append({
                        "source_file": src_file,
                        "company": norm["company"],
                        "fy_short": norm["fy_short"],
                        "scope": scope,
                        "metric_target": mname,
                        "before": old_val,
                        "after": None,
                        "page_number": norm.get("page_number"),
                    })
                continue

            if norm["verdict"] == "WRONG_SCOPE_MOVE" and target_scope:
                agent_cleared_slots.add((scope, mname))
                if target_item is not None and target_item.get("final_value") is not None:
                    src_old = target_item.get("final_value")
                    target_item["final_value"] = None
                    target_item["winning_candidate"] = None
                    target_item["final_forensic_summary"] = (
                        f"Cleared by {src_file} (WRONG_SCOPE_MOVE): Moved from {scope} to {target_scope}. {norm['notes']}"
                    )
                    target_item.setdefault("rejection_audit_log", []).append(
                        f"[CLEARED WRONG_SCOPE_MOVE ({src_file})]: Moved from {scope} to {target_scope}."
                    )
                    file_dirty = True
                    applied_changes.append({
                        "source_file": src_file,
                        "company": norm["company"],
                        "fy_short": norm["fy_short"],
                        "scope": scope,
                        "metric_target": mname,
                        "before": src_old,
                        "after": None,
                        "page_number": norm["page_number"],
                    })

                dest_item = cons_map.get(mname) if target_scope == "Consolidated" else std_map.get(mname)
                if dest_item is not None and (dest_item.get("final_value") is None or norm.get("overwrite_target")):
                    dest_old = dest_item.get("final_value")
                    cand_obj = {
                        "metric_target": mname,
                        "forensic_reasoning_log": f"Verified visually by {src_file}: {norm['notes']}",
                        "entity_context": target_scope,
                        "scope_conviction_proof": norm["scope_conviction_proof"],
                        "source_type": "AGENT_VISUAL_VERIFICATION",
                        "verbatim_source_text": norm["verbatim_source_text"],
                        "declared_unit": norm["declared_unit"],
                        "current_year_value": norm["verified_value"],
                        "page_number": norm["page_number"],
                        "printed_page_number": str(norm["printed_page_number"]) if norm["printed_page_number"] is not None else None,
                        "page_verbatim_proof_above": norm["page_verbatim_proof_above"],
                        "page_verbatim_proof_below": norm["page_verbatim_proof_below"],
                        "absolute_page_confirmation": True,
                        "table_or_section": norm["table_or_section"],
                        "company_definition_quote": None,
                    }
                    dest_item["final_value"] = norm["verified_value"]
                    dest_item["winning_candidate"] = cand_obj
                    dest_item.setdefault("rejection_audit_log", []).append(
                        f"[APPLIED WRONG_SCOPE_MOVE ({src_file})]: Moved from {scope} to {target_scope} val={norm['verified_value']!r} p.{norm['page_number']}."
                    )
                    harvested.setdefault(mname, []).append(cand_obj)
                    agent_written_slots.add((target_scope, mname))
                    file_dirty = True
                    applied_changes.append({
                        "source_file": src_file,
                        "company": norm["company"],
                        "fy_short": norm["fy_short"],
                        "scope": target_scope,
                        "metric_target": mname,
                        "before": dest_old,
                        "after": norm["verified_value"],
                        "page_number": norm["page_number"],
                    })
                continue

            if target_item is None:
                continue
            old_val = target_item.get("final_value")
            opp_scope = "Standalone" if scope == "Consolidated" else "Consolidated"
            opp_item = std_map.get(mname) if scope == "Consolidated" else cons_map.get(mname)
            if old_val == norm["verified_value"] and norm["verdict"] == "CONFIRMED_FN":
                continue

            cand_obj = {
                "metric_target": mname,
                "forensic_reasoning_log": f"Verified visually by {src_file}: {norm['notes']}",
                "entity_context": scope,
                "scope_conviction_proof": norm["scope_conviction_proof"],
                "source_type": "AGENT_VISUAL_VERIFICATION",
                "verbatim_source_text": norm["verbatim_source_text"],
                "declared_unit": norm["declared_unit"],
                "current_year_value": norm["verified_value"],
                "page_number": norm["page_number"],
                "printed_page_number": str(norm["printed_page_number"]) if norm["printed_page_number"] is not None else None,
                "page_verbatim_proof_above": norm["page_verbatim_proof_above"],
                "page_verbatim_proof_below": norm["page_verbatim_proof_below"],
                "absolute_page_confirmation": True,
                "table_or_section": norm["table_or_section"],
                "company_definition_quote": None,
            }
            target_item["final_value"] = norm["verified_value"]
            target_item["winning_candidate"] = cand_obj
            logs = target_item.setdefault("rejection_audit_log", [])
            logs.append(f"[APPLIED AGENT PATCH ({src_file})]: {norm['verdict']} val={norm['verified_value']!r} p.{norm['page_number']}.")
            harvested.setdefault(mname, []).append(cand_obj)
            agent_written_slots.add((scope, mname))
            file_dirty = True
            applied_changes.append({
                "source_file": src_file,
                "company": norm["company"],
                "fy_short": norm["fy_short"],
                "scope": scope,
                "metric_target": mname,
                "before": old_val,
                "after": norm["verified_value"],
                "page_number": norm["page_number"],
            })

            # On legacy WRONG_SCOPE_MOVE (no target_scope), clear the opposite scope if it holds an equivalent value
            if (
                norm["verdict"] == "WRONG_SCOPE_MOVE"
                and (opp_scope, mname) not in patched_slots
                and opp_item is not None
                and opp_item.get("final_value") is not None
            ):
                opp_old = opp_item.get("final_value")
                eq, _ = _nums_equiv(opp_old, norm["verified_value"])
                if eq:
                    opp_item["final_value"] = None
                    opp_item["winning_candidate"] = None
                    opp_item.setdefault("rejection_audit_log", []).append(
                        f"[CLEARED OPPOSITE SCOPE ({src_file})]: Value {opp_old!r} belonged to {scope}, moved via WRONG_SCOPE_MOVE."
                    )
                    agent_cleared_slots.add((opp_scope, mname))
                    applied_changes.append({
                        "source_file": src_file,
                        "company": norm["company"],
                        "fy_short": norm["fy_short"],
                        "scope": opp_scope,
                        "metric_target": mname,
                        "before": opp_old,
                        "after": None,
                        "page_number": norm["page_number"],
                    })

        if file_dirty:
            cleaned, cleanup_ch, _ = apply_pure_json_cleanup(raw, stem=jf.stem)
            protected_clears = agent_cleared_slots - agent_written_slots
            if protected_clears:
                c_cons = cleaned.get("finalized_consolidated_metrics", [])
                c_std = cleaned.get("finalized_standalone_metrics", [])
                c_cons_map = {m["metric_target"]: m for m in c_cons}
                c_std_map = {m["metric_target"]: m for m in c_std}
                for cl_scope, cl_mname in protected_clears:
                    cl_item = c_cons_map.get(cl_mname) if cl_scope == "Consolidated" else c_std_map.get(cl_mname)
                    if cl_item is not None and cl_item.get("final_value") is not None:
                        cl_item["final_value"] = None
                        cl_item["winning_candidate"] = None
                        cl_item.setdefault("rejection_audit_log", []).append(
                            "[RE-CLEARED POST-CLEANUP]: Blocked Fix 2 resurrection of agent-cleared slot."
                        )
                if isinstance(cleaned.get("totals"), dict):
                    cleaned["totals"]["metrics_found_cons"] = sum(
                        1 for m in c_cons if m.get("final_value") is not None
                    )
                    cleaned["totals"]["metrics_found_std"] = sum(
                        1 for m in c_std if m.get("final_value") is not None
                    )
            modified_jsons.append((jf, cleaned))

    print(f"Prepared {len(applied_changes)} slot patch(es) across {len(modified_jsons)} JSON file(s).", flush=True)

    if args.apply and modified_jsons:
        assert backup_dir is not None
        dirty_companies = sorted({jf.parent.name for jf, _ in modified_jsons})
        progress_path = root_dir / "progress_log.json"
        files_to_backup: list[Path] = []
        for jf, _ in modified_jsons:
            files_to_backup.append(jf)
            xp = jf.with_suffix(".xlsx")
            if xp.exists():
                files_to_backup.append(xp)
        for comp in dirty_companies:
            mp = root_dir / comp / f"{comp}_Megasheet.xlsx"
            if mp.exists():
                files_to_backup.append(mp)
        for gp in (
            progress_path,
            root_dir / "final_extractions_consolidated.xlsx",
            root_dir / "final_extractions_standalone.xlsx",
        ):
            if gp.exists():
                files_to_backup.append(gp)

        tar_path = _build_backup_tar(backup_dir, root_dir, files_to_backup)
        print(f"Backup written: {tar_path} ({tar_path.stat().st_size:,} bytes)", flush=True)

        for idx_j, (jf, cleaned) in enumerate(modified_jsons, start=1):
            _write_json_atomic(jf, cleaned)
            _rebuild_tier1_xlsx_atomic(cleaned, jf.with_suffix(".xlsx"))
            if idx_j % 25 == 0 or idx_j == len(modified_jsons):
                print(f"[Apply Progress] Tier 1 JSON+XLSX: {idx_j}/{len(modified_jsons)}", flush=True)

        for idx_c, comp in enumerate(dirty_companies, start=1):
            comp_entries = []
            for xp in sorted((root_dir / comp).glob("*_POC3.xlsx")):
                m = re.match(r"^(\d+)_POC3$", xp.stem)
                fy_s = f"FY{m.group(1)[-2:]}" if m else xp.stem
                comp_entries.append((fy_s, xp))
            if comp_entries:
                build_company_megasheet(comp, comp_entries, root_dir / comp / f"{comp}_Megasheet.xlsx")
            if idx_c % 10 == 0 or idx_c == len(dirty_companies):
                print(f"[Apply Progress] Tier 2 Megasheets: {idx_c}/{len(dirty_companies)}", flush=True)

        all_global = []
        for sub in sorted(root_dir.iterdir()):
            if not sub.is_dir() or sub.name.startswith("."):
                continue
            for xp in sorted(sub.glob("*_POC3.xlsx")):
                m = re.match(r"^(\d+)_POC3$", xp.stem)
                fy_s = f"FY{m.group(1)[-2:]}" if m else xp.stem
                all_global.append((sub.name, fy_s, xp))
        print(f"[Apply Progress] Rebuilding Tier 3 Global Masters ({len(all_global)} PDFs)...", flush=True)
        c_p, s_p = build_global_master_sheets(all_global, root_dir)
        print(f"Rebuilt {len(dirty_companies)} Megasheet(s) & Global Masters ({len(all_global)} PDFs): {c_p.name}, {s_p.name}", flush=True)

        if progress_path.exists():
            pdata = json.loads(progress_path.read_text(encoding="utf-8"))
            by_rel = {
                str(jf.relative_to(root_dir)): (
                    int((cleaned.get("totals") or {}).get("metrics_found_cons", 0)),
                    int((cleaned.get("totals") or {}).get("metrics_found_std", 0)),
                )
                for jf, cleaned in modified_jsons
            }
            for entry in (pdata.get("pdfs") or {}).values():
                if not isinstance(entry, dict):
                    continue
                for k in list(entry.keys()):
                    if any(tok in k.lower() for tok in ("cost", "inr", "usd")):
                        entry.pop(k, None)
                oj = str(entry.get("output_json") or "")
                rel_match = next((rk for rk in by_rel if oj.endswith("/" + rk) or oj == rk), None)
                if rel_match is not None:
                    entry["cons_found"], entry["std_found"] = by_rel[rel_match]
                    entry["updated_at"] = _now_iso()
            pdata["updated_at"] = _now_iso()
            _write_json_atomic(progress_path, pdata)

    if report_dir is not None:
        report_dir.mkdir(parents=True, exist_ok=True)
        rep = {
            "generated_at": _now_iso(),
            "mode": "apply" if args.apply else "dry-run",
            "raw_records": len(raw_records),
            "accepted": len(accepted),
            "confirmed_correct": confirmed_correct,
            "skipped_null": skipped_null,
            "skipped_oversize": skipped_oversize,
            "rejected": rejected,
            "pdf_mismatches": list(pdf_mismatches.values()),
            "applied_changes": applied_changes,
            "elapsed_seconds": round(time.time() - t0, 2),
        }
        _write_json_atomic(report_dir / args.report_name, rep)


if __name__ == "__main__":
    main()
