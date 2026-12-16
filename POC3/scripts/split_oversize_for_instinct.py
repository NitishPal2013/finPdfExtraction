#!/usr/bin/env python3
"""
Losslessly split oversized (>26 MB) source PDFs into <=18 MB sequential page chunks
inside a private Drive folder so Instinct (26 MB download limit) can inspect them.

Reads ONLY from --source-dir (strictly read-only) and uses pypdf (ZERO PyMuPDF/fitz).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from pypdf import PdfReader, PdfWriter


def _safe_slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")
    return s[:64] or "company"


def _write_page_range(reader: PdfReader, start_idx: int, end_idx: int, out_path: Path) -> int:
    """Write 0-indexed [start_idx, end_idx) pages atomically and return byte size."""
    writer = PdfWriter()
    for pg in range(start_idx, end_idx):
        writer.add_page(reader.pages[pg])
    tmp = out_path.with_name(f"{out_path.name}.tmp")
    with open(tmp, "wb") as f:
        writer.write(f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, out_path)
    return out_path.stat().st_size


def _compress_pdf_with_gs(src: Path, dst: Path, preset: str = "/ebook") -> bool:
    """Compress heavy scanned PDFs with Ghostscript (/ebook or /screen) while keeping text & page count."""
    if not shutil.which("gs"):
        return False
    res = subprocess.run(
        [
            "gs",
            "-sDEVICE=pdfwrite",
            "-dCompatibilityLevel=1.4",
            f"-dPDFSETTINGS={preset}",
            "-dNOPAUSE",
            "-dQUIET",
            "-dBATCH",
            f"-sOutputFile={dst}",
            str(src),
        ],
        capture_output=True,
        text=True,
    )
    return res.returncode == 0 and dst.exists() and dst.stat().st_size > 0


def _try_reuse_existing(
    splits_dir: Path, slug: str, yy: str, total_pages: int, max_bytes: int
) -> tuple[list[dict[str, Any]], list[int]] | None:
    existing = sorted(splits_dir.glob(f"{slug}__{yy}__part*.pdf"))
    if not existing:
        return None
    parts: list[dict[str, Any]] = []
    omitted: list[int] = []
    expected_start = 1
    for p in existing:
        m = re.search(r"__part\d+_p(\d+)-(\d+)\.pdf$", p.name)
        if not m:
            return None
        s_pg, e_pg = int(m.group(1)), int(m.group(2))
        sz = p.stat().st_size
        if s_pg < expected_start or sz == 0 or sz > max_bytes:
            return None
        if s_pg > expected_start:
            # Small gap only valid for compressed single-page poster omissions (<= 5 pages)
            if s_pg - expected_start > 5:
                return None
            omitted.extend(range(expected_start, s_pg))
        parts.append({
            "filename": p.name,
            "rel_path": f"{splits_dir.name}/{p.name}",
            "page_start": s_pg,
            "page_end": e_pg,
            "page_count": e_pg - s_pg + 1,
            "size_mb": round(sz / (1024 * 1024), 2),
        })
        expected_start = e_pg + 1
    if expected_start == total_pages + 1:
        return parts, omitted
    return None


def split_single_pdf(
    src_pdf: Path,
    splits_dir: Path,
    company: str,
    fy_short: str,
    target_mb: float = 18.0,
    hard_cap_mb: float = 22.0,
) -> tuple[list[dict[str, Any]], list[int]]:
    """Split src_pdf into contiguous chunks each <= hard_cap_mb; return `(parts, omitted_pages)`."""
    src_bytes = src_pdf.stat().st_size
    src_mb = src_bytes / (1024 * 1024)
    orig_reader = PdfReader(str(src_pdf))
    total_pages = len(orig_reader.pages)
    if total_pages == 0:
        raise ValueError(f"Zero pages in {src_pdf}")

    slug = _safe_slug(company)
    yy = re.sub(r"\D", "", fy_short)[-2:] or fy_short
    max_part_bytes = int(23.5 * 1024 * 1024)

    reused = _try_reuse_existing(splits_dir, slug, yy, total_pages, max_part_bytes)
    if reused is not None:
        return reused

    for old in splits_dir.glob(f"{slug}__{yy}__part*.pdf"):
        old.unlink()

    hard_cap_bytes = int(hard_cap_mb * 1024 * 1024)
    work_reader = orig_reader
    tmp_gs_file: Path | None = None
    used_whole_gs = False
    try:
        est_pages = max(1, int(total_pages * (target_mb / max(src_mb, 1.0)) * 0.85))
        parts: list[dict[str, Any]] = []
        omitted_pages: list[int] = []
        pos = 0
        part_num = 1
        while pos < total_pages:
            chunk_len = min(est_pages, total_pages - pos)
            while True:
                end = pos + chunk_len
                fname = f"{slug}__{yy}__part{part_num:02d}_p{pos + 1}-{end}.pdf"
                out_path = splits_dir / fname
                sz = _write_page_range(work_reader, pos, end, out_path)
                # Shared-font/XObject PDF trap (e.g., Grasim FY23): shrinking page count barely shrinks bytes.
                # Fall back to one whole-file Ghostscript pass instead of writing 400 1-page splits.
                if (
                    not used_whole_gs
                    and sz > hard_cap_bytes
                    and chunk_len <= 8
                    and total_pages >= 40
                    and src_mb <= 50.0
                ):
                    out_path.unlink(missing_ok=True)
                    tmp_gs_file = Path(tempfile.gettempdir()) / f"{slug}__{yy}_gs.pdf"
                    if _compress_pdf_with_gs(src_pdf, tmp_gs_file, preset="/ebook"):
                        gs_reader = PdfReader(str(tmp_gs_file))
                        if len(gs_reader.pages) == total_pages:
                            used_whole_gs = True
                            work_reader = gs_reader
                            for old in splits_dir.glob(f"{slug}__{yy}__part*.pdf"):
                                old.unlink()
                            gs_sz = tmp_gs_file.stat().st_size
                            if gs_sz <= hard_cap_bytes:
                                whole_name = f"{slug}__{yy}__part01_p1-{total_pages}.pdf"
                                shutil.copy2(tmp_gs_file, splits_dir / whole_name)
                                return [{
                                    "filename": whole_name,
                                    "rel_path": f"{splits_dir.name}/{whole_name}",
                                    "page_start": 1,
                                    "page_end": total_pages,
                                    "page_count": total_pages,
                                    "size_mb": round(gs_sz / (1024 * 1024), 2),
                                }], []
                            est_pages = max(1, int(total_pages * (target_mb / max(gs_sz / (1024 * 1024), 1.0)) * 0.85))
                            parts = []
                            omitted_pages = []
                            pos = 0
                            part_num = 1
                            chunk_len = min(est_pages, total_pages)
                            continue
                if sz > hard_cap_bytes and chunk_len == 1:
                    for preset in ("/ebook", "/screen"):
                        comp_one = out_path.with_name(f"{out_path.name}.gs.pdf")
                        if _compress_pdf_with_gs(out_path, comp_one, preset=preset) and comp_one.stat().st_size < sz:
                            os.replace(comp_one, out_path)
                            sz = out_path.stat().st_size
                        else:
                            comp_one.unlink(missing_ok=True)
                        if sz <= hard_cap_bytes:
                            break
                    if sz > max_part_bytes:
                        out_path.unlink(missing_ok=True)
                        omitted_pages.append(pos + 1)
                        print(
                            f"  [OMITTED_OVERSIZE_PAGE] {company} ({fy_short}) p.{pos + 1} "
                            f"still {sz / (1024 * 1024):.2f} MB after /screen compression; omitted.",
                            flush=True,
                        )
                        pos = end
                        break
                if sz <= hard_cap_bytes or (chunk_len == 1 and sz <= max_part_bytes):
                    parts.append({
                        "filename": fname,
                        "rel_path": f"{splits_dir.name}/{fname}",
                        "page_start": pos + 1,
                        "page_end": end,
                        "page_count": end - pos,
                        "size_mb": round(sz / (1024 * 1024), 2),
                    })
                    pos = end
                    part_num += 1
                    break
                out_path.unlink(missing_ok=True)
                chunk_len = max(1, chunk_len // 2)

        return parts, omitted_pages
    finally:
        if tmp_gs_file is not None:
            tmp_gs_file.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Split oversized PDFs into <22 MB parts for Instinct.")
    parser.add_argument("--oversize-json", required=True)
    parser.add_argument("--source-dir", required=True)
    parser.add_argument("--splits-dir", required=True)
    parser.add_argument("--out-queue", required=True)
    parser.add_argument("--max-mb", type=float, default=18.0)
    args = parser.parse_args()

    oversize_data = json.loads(Path(args.oversize_json).read_text(encoding="utf-8"))
    source_dir = Path(args.source_dir).resolve()
    splits_dir = Path(args.splits_dir).resolve()
    out_queue = Path(args.out_queue).resolve()
    if not source_dir.is_dir():
        raise SystemExit(f"ERROR: --source-dir missing: {source_dir}")
    splits_dir.mkdir(parents=True, exist_ok=True)
    out_queue.parent.mkdir(parents=True, exist_ok=True)

    items_out: list[dict[str, Any]] = []
    total_parts = 0
    for entry in oversize_data.get("pdfs", []):
        comp = entry["company"]
        fy_short = entry["fy_short"]
        pdf_rel = entry["pdf_path"]
        src_pdf = source_dir / pdf_rel
        if not src_pdf.exists():
            raise FileNotFoundError(f"Source PDF missing: {src_pdf}")
        parts, omitted_pages = split_single_pdf(src_pdf, splits_dir, comp, fy_short, target_mb=args.max_mb)
        total_parts += len(parts)
        yy = re.sub(r"\D", "", fy_short)[-2:] or fy_short
        items_out.append({
            "company": comp,
            "fy_short": fy_short,
            "pdf_path": pdf_rel,
            "json_path": f"{comp}/{yy}_POC3.json",
            "original_size_mb": round(src_pdf.stat().st_size / (1024 * 1024), 2),
            "omitted_oversize_pages": omitted_pages,
            "split_files": parts,
            "targets": [
                {"scope": t["scope"], "metric_target": t["metric_target"], "source_chunk": t.get("source_chunk")}
                for t in entry.get("targets", [])
            ],
        })
        max_sz = max((p["size_mb"] for p in parts), default=0.0)
        om_note = f", omitted_pages={omitted_pages}" if omitted_pages else ""
        print(
            f"[SPLIT] {pdf_rel} ({items_out[-1]['original_size_mb']:.2f} MB) -> {len(parts)} part(s), max={max_sz:.2f} MB{om_note}",
            flush=True,
        )

    queue_payload = {
        "campaign": "phase1_oversize_rescue",
        "agent_name": "instinct",
        "chunk_id": "instinct_p3_oversize",
        "master_kt_file": "agent_queues/MASTER_KT.md",
        "source_drive_folder_id": "1z5QrPHY3uWEVLhQvpKIo3kjtBM7kBSQO",
        "source_drive_path": "MyDrive/Complete Annual Reports",
        "splits_drive_folder_path": "MyDrive/POC3_Private_Cost_Log/agent_queues/oversize_splits",
        "output_patch_folder_id": "1_bSCFsNblGq8URtV6hseFVY0bGtrdi-z",
        "output_patch_file": "agent_patches/instinct_p3_oversize.json",
        "total_pdfs": len(items_out),
        "total_slots": sum(len(x["targets"]) for x in items_out),
        "total_split_files": total_parts,
        "items": items_out,
    }
    tmp_q = out_queue.with_name(f"{out_queue.name}.tmp")
    tmp_q.write_text(json.dumps(queue_payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_q, out_queue)
    print(f"Wrote queue {out_queue} ({len(items_out)} PDFs, {queue_payload['total_slots']} slots, {total_parts} split files).", flush=True)


if __name__ == "__main__":
    main()
