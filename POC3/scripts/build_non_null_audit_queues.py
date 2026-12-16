#!/usr/bin/env python3
"""
Build chunked Instinct Non-Null Verification & Correction queues (`non_null_01.json` .. `non_null_NN.json`)
across all Phase 1 `<Company>/<YY>_POC3.json` deliverables.

Strictly Pure-JSON + `pypdf`/Ghostscript oversize splitting (ZERO PyMuPDF / `fitz`).
Reads `Complete Annual Reports` strictly read-only and writes queues only to `--out-dir`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from POC3.core.cleanup import _extract_fy_short, _nums_equiv
from POC3.scripts.split_oversize_for_instinct import _safe_slug, split_single_pdf

_STRICT_STANDALONE_NOTE_RE = re.compile(
    r"(no\s+subsidiar|does\s+not\s+have\s+any\s+subsidiar|has\s+no\s+subsidiar|"
    r"no\s+consolidated\s+financial\s+statements?|contains\s+no\s+consolidated\s+statements?|"
    r"contains\s+only\s+(?:the\s+company'?s\s+)?standalone(?:\s+financial)?\s+statements?|"
    r"standalone[- ]only\s+(?:report|file|annual\s+report)|zero\s+subsidiar)",
    re.I,
)
_CORE_DUPLICATE_CHECK_METRICS = (
    "EBITDA",
    "EBIT",
    "EBITDA Margin",
    "EBIT Margin",
    "Net Debt",
    "Net Surplus Cash",
)


def _write_json_atomic(path: Path, payload: Any) -> None:
    tmp = path.with_name(f"{path.name}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _discover_prior_standalone_companies(prior_patches_dir: Path | None) -> set[str]:
    companies: set[str] = set()
    if prior_patches_dir is None or not prior_patches_dir.is_dir():
        return companies
    for pf in sorted(prior_patches_dir.glob("*.json")):
        if pf.name == "MANIFEST.json":
            continue
        try:
            raw = json.loads(pf.read_text(encoding="utf-8"))
        except Exception:
            continue
        recs = raw if isinstance(raw, list) else raw.get("patches", raw.get("items", raw.get("records", [])))
        for rec in recs:
            if not isinstance(rec, dict):
                continue
            comp = str(rec.get("company") or "").strip()
            if not comp:
                continue
            if rec.get("pdf_is_standalone_only") is True:
                companies.add(comp)
                continue
            blob = " | ".join(str(rec.get(k) or "") for k in ("notes", "evidence", "scope_conviction_proof"))
            if _STRICT_STANDALONE_NOTE_RE.search(blob):
                companies.add(comp)
    return companies


def _collect_pdf_slots(
    jf: Path,
    root_dir: Path,
    priority_companies: set[str],
    max_bytes: int,
) -> tuple[dict[str, Any] | None, int]:
    """Return `(pdf_entry_or_none, skipped_agent_verified_slots)`."""
    raw = json.loads(jf.read_text(encoding="utf-8"))
    comp = str(raw.get("company") or jf.parent.name).strip()
    m = re.match(r"^(\d+)_POC3$", jf.stem)
    yy = m.group(1)[-2:] if m else ""
    fy_short = _extract_fy_short(str(raw.get("fy_year") or ""), jf.stem)
    if not fy_short and yy:
        fy_short = f"FY{yy}"

    cons_list = raw.get("finalized_consolidated_metrics", [])
    std_list = raw.get("finalized_standalone_metrics", [])
    cons_vals = {m_item["metric_target"]: m_item.get("final_value") for m_item in cons_list}
    std_vals = {m_item["metric_target"]: m_item.get("final_value") for m_item in std_list}

    slots: list[dict[str, Any]] = []
    skipped_agent_verified = 0
    for scope_name, mlist, opp_vals in (
        ("Consolidated", cons_list, std_vals),
        ("Standalone", std_list, cons_vals),
    ):
        for item in mlist:
            fval = item.get("final_value")
            if fval is None:
                continue
            wc = item.get("winning_candidate") or {}
            if wc.get("source_type") == "AGENT_VISUAL_VERIFICATION":
                skipped_agent_verified += 1
                continue
            mname = item["metric_target"]
            verb = str(wc.get("verbatim_source_text") or "").strip()
            if len(verb) > 240:
                verb = verb[:237] + "..."
            slots.append({
                "scope": scope_name,
                "metric_target": mname,
                "current_value": str(fval),
                "current_unit": str(wc.get("declared_unit") or "Unstated"),
                "current_page": wc.get("page_number"),
                "current_source_type": str(wc.get("source_type") or ""),
                "current_section": str(wc.get("table_or_section") or ""),
                "current_verbatim": verb,
                "opposite_scope_value": str(opp_vals.get(mname)) if opp_vals.get(mname) is not None else None,
            })

    if not slots:
        return None, skipped_agent_verified

    pdf_rel = f"{jf.parent.name}/{yy}.pdf" if yy else f"{jf.parent.name}/{jf.stem.replace('_POC3', '')}.pdf"
    pdf_path = root_dir / pdf_rel
    pdf_size_bytes = pdf_path.stat().st_size if pdf_path.exists() else 0
    pdf_size_mb = round(pdf_size_bytes / (1024 * 1024), 2) if pdf_size_bytes else None

    is_dup_core = False
    for cm in _CORE_DUPLICATE_CHECK_METRICS:
        cv, sv = cons_vals.get(cm), std_vals.get(cm)
        if cv is not None and sv is not None:
            eq, _ = _nums_equiv(cv, sv)
            if eq:
                is_dup_core = True
                break

    in_priority_comp = comp in priority_companies
    priority_tier = 1 if (in_priority_comp or is_dup_core) else 2
    priority_reasons: list[str] = []
    if in_priority_comp:
        priority_reasons.append("standalone_only_company_family")
    if is_dup_core:
        priority_reasons.append("cons_equals_std_core_metric")

    entry = {
        "company": comp,
        "fy_short": fy_short,
        "pdf_file": pdf_rel,
        "pdf_exists": pdf_path.exists(),
        "pdf_size_bytes": pdf_size_bytes,
        "pdf_size_mb": pdf_size_mb,
        "is_oversize": bool(pdf_size_bytes > max_bytes),
        "oversize_parts_folder": None,
        "split_files": [],
        "omitted_oversize_pages": [],
        "priority_tier": priority_tier,
        "priority_reasons": priority_reasons,
        "slots": slots,
    }
    return entry, skipped_agent_verified


def _drive_rel_path(path: Path) -> str:
    s = str(path)
    marker = "/MyDrive/"
    if marker in s:
        return "MyDrive/" + s.split(marker, 1)[1]
    return str(path)


def _chunk_entries(entries: list[dict[str, Any]], batch_size_pdfs: int) -> list[list[dict[str, Any]]]:
    return [entries[i : i + batch_size_pdfs] for i in range(0, len(entries), batch_size_pdfs)]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build chunked Instinct Non-Null Verification & Correction queues from Phase 1 POC3 JSONs."
    )
    parser.add_argument("--dir", default="/content/drive/MyDrive/Complete Annual Reports", help="Source Phase 1 Drive root")
    parser.add_argument("--out-dir", default="/content/drive/MyDrive/POC3_Private_Cost_Log/non_null_queues", help="Output queues folder")
    parser.add_argument("--oversize-dir", default="/content/drive/MyDrive/POC3_Private_Cost_Log/oversize_splits", help="Folder holding <22 MB split PDFs")
    parser.add_argument("--prior-patches-dir", default="/content/drive/MyDrive/POC3_Private_Cost_Log/agent_patches", help="Prior FN patches folder for standalone-only company detection")
    parser.add_argument("--patches-out-rel", default="non_null_patches", help="Relative output folder label for patch files")
    parser.add_argument("--batch-size-pdfs", type=int, default=50, help="Max PDFs per batch file (default: 50)")
    parser.add_argument("--max-bytes", type=int, default=25_500_000, help="Size threshold above which PDFs require splits (default: 25500000)")
    parser.add_argument("--split-oversize", action="store_true", help="Pre-split newly discovered >max-bytes PDFs into --oversize-dir using pypdf+gs")
    args = parser.parse_args()

    root_dir = Path(args.dir).resolve()
    out_dir = Path(args.out_dir).resolve()
    oversize_dir = Path(args.oversize_dir).resolve()
    prior_patches_dir = Path(args.prior_patches_dir).resolve() if args.prior_patches_dir else None

    if not root_dir.is_dir():
        raise SystemExit(f"ERROR: --dir does not exist: {root_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    oversize_dir.mkdir(parents=True, exist_ok=True)

    # Clear old non_null_*.json batch files so regenerated MANIFEST stays 1:1 clean
    for old_q in out_dir.glob("non_null_*.json"):
        old_q.unlink()

    priority_companies = _discover_prior_standalone_companies(prior_patches_dir)
    print(f"Identified {len(priority_companies)} standalone-only priority companies from prior patches.", flush=True)

    json_files = sorted(root_dir.glob("*/*_POC3.json"))
    all_entries: list[dict[str, Any]] = []
    skipped_agent_slots = 0
    oversize_count = 0
    newly_split_count = 0

    for jf in json_files:
        entry, sk = _collect_pdf_slots(jf, root_dir, priority_companies, args.max_bytes)
        skipped_agent_slots += sk
        if entry is None:
            continue
        if entry["is_oversize"] and entry["pdf_exists"]:
            oversize_count += 1
            if args.split_oversize:
                src_pdf = root_dir / entry["pdf_file"]
                slug = _safe_slug(entry["company"])
                yy_s = re.sub(r"[^0-9]", "", entry["fy_short"])[-2:] or entry["fy_short"]
                existing_before = bool(list(oversize_dir.glob(f"{slug}__{yy_s}__part*.pdf")))
                parts, omitted = split_single_pdf(src_pdf, oversize_dir, entry["company"], entry["fy_short"])
                entry["oversize_parts_folder"] = _drive_rel_path(oversize_dir)
                entry["split_files"] = parts
                entry["omitted_oversize_pages"] = omitted
                if not existing_before:
                    newly_split_count += 1
                print(
                    f"[OVERSIZE READY] {entry['pdf_file']} ({entry['pdf_size_mb']} MB) -> {len(parts)} part(s)",
                    flush=True,
                )
        all_entries.append(entry)

    wave1 = sorted(
        [e for e in all_entries if e["priority_tier"] == 1],
        key=lambda x: (x["company"].lower(), x["fy_short"]),
    )
    wave2 = sorted(
        [e for e in all_entries if e["priority_tier"] == 2],
        key=lambda x: (x["company"].lower(), x["fy_short"]),
    )

    wave1_chunks = _chunk_entries(wave1, args.batch_size_pdfs)
    wave2_chunks = _chunk_entries(wave2, args.batch_size_pdfs)
    all_tagged_chunks = [(1, ch) for ch in wave1_chunks] + [(2, ch) for ch in wave2_chunks]

    kt_src = _PROJECT_ROOT / "POC3/docs/NON_NULL_AUDIT_KT.md"
    if kt_src.exists():
        shutil.copy2(kt_src, out_dir / "NON_NULL_AUDIT_KT.md")

    manifest_batches: list[dict[str, Any]] = []
    for idx, (tier, chunk) in enumerate(all_tagged_chunks, start=1):
        bname = f"non_null_{idx:02d}.json"
        out_patch = f"{args.patches_out_rel}/instinct_nn_{idx:02d}.json"
        n_slots = sum(len(x["slots"]) for x in chunk)
        payload = {
            "campaign": "phase1_full_non_null_audit",
            "agent_name": "instinct",
            "batch_id": f"non_null_{idx:02d}",
            "priority_tier": tier,
            "kt_files": [
                "agent_queues/MASTER_KT.md",
                f"{out_dir.name}/NON_NULL_AUDIT_KT.md",
            ],
            "source_drive_folder_id": "1z5QrPHY3uWEVLhQvpKIo3kjtBM7kBSQO",
            "source_drive_path": "MyDrive/Complete Annual Reports",
            "output_patch_file": out_patch,
            "total_pdfs": len(chunk),
            "total_slots": n_slots,
            "items": chunk,
        }
        _write_json_atomic(out_dir / bname, payload)
        manifest_batches.append({
            "batch_id": f"non_null_{idx:02d}",
            "queue_file": bname,
            "output_patch_file": out_patch,
            "priority_tier": tier,
            "total_pdfs": len(chunk),
            "total_slots": n_slots,
            "oversize_pdfs": sum(1 for x in chunk if x["is_oversize"]),
            "first_company": chunk[0]["company"] if chunk else None,
            "last_company": chunk[-1]["company"] if chunk else None,
        })

    w1_batches = [b["batch_id"] for b in manifest_batches if b["priority_tier"] == 1]
    w2_batches = [b["batch_id"] for b in manifest_batches if b["priority_tier"] == 2]
    manifest = {
        "campaign": "phase1_full_non_null_audit",
        "source_dir": str(root_dir),
        "total_poc3_jsons_scanned": len(json_files),
        "total_active_pdfs_queued": len(all_entries),
        "total_non_null_slots_queued": sum(len(x["slots"]) for x in all_entries),
        "skipped_already_agent_verified_slots": skipped_agent_slots,
        "oversize_pdfs_total": oversize_count,
        "oversize_pdfs_newly_split": newly_split_count,
        "wave1": {
            "total_pdfs": len(wave1),
            "total_slots": sum(len(x["slots"]) for x in wave1),
            "batch_count": len(wave1_chunks),
            "first_batch": w1_batches[0] if w1_batches else None,
            "last_batch": w1_batches[-1] if w1_batches else None,
        },
        "wave2": {
            "total_pdfs": len(wave2),
            "total_slots": sum(len(x["slots"]) for x in wave2),
            "batch_count": len(wave2_chunks),
            "first_batch": w2_batches[0] if w2_batches else None,
            "last_batch": w2_batches[-1] if w2_batches else None,
        },
        "batches": manifest_batches,
    }
    _write_json_atomic(out_dir / "MANIFEST.json", manifest)

    print("\n=== Non-Null Audit Queue Summary ===", flush=True)
    print(f"Scanned JSONs              : {len(json_files)}", flush=True)
    print(f"Active PDFs queued         : {len(all_entries)}", flush=True)
    print(f"Non-null slots queued      : {manifest['total_non_null_slots_queued']}", flush=True)
    print(f"Agent-verified skipped     : {skipped_agent_slots}", flush=True)
    print(f"Oversize (>25.5MB) PDFs    : {oversize_count} (newly split: {newly_split_count})", flush=True)
    print(
        f"Wave 1 (Priority)          : {len(wave1)} PDFs, {manifest['wave1']['total_slots']} slots, "
        f"{len(wave1_chunks)} batches ({manifest['wave1']['first_batch']}..{manifest['wave1']['last_batch']})",
        flush=True,
    )
    print(
        f"Wave 2 (Full Phase 1)      : {len(wave2)} PDFs, {manifest['wave2']['total_slots']} slots, "
        f"{len(wave2_chunks)} batches ({manifest['wave2']['first_batch']}..{manifest['wave2']['last_batch']})",
        flush=True,
    )


if __name__ == "__main__":
    main()
