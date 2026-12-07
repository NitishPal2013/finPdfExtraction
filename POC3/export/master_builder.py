"""
Tier 2 & Tier 3 Deliverable Builder for POC3 (Green Tick / Red Cross Presence Matrices).

- Tier 1: Per-PDF `_POC3.xlsx` + `_POC3.json` (numeric values + full forensic audit details)
- Tier 2: Per-Company Megasheet (`<Company>_Megasheet.xlsx`)
    - `Consolidated` sheet: Presence matrix (✅ if disclosed, ❌ if missing) across all years
    - `Standalone` sheet:   Presence matrix (✅ if disclosed, ❌ if missing) across all years
- Tier 3: Global Master Sheets right in `<output_dir>/`:
    - `final_extractions_consolidated.xlsx` (`Consolidated` presence matrix across all companies & years)
    - `final_extractions_standalone.xlsx`   (`Standalone` presence matrix across all companies & years)

All writes use atomic `.tmp` -> `os.replace` so Google Drive FUSE mounts never
observe partially written or corrupted workbooks on disconnect.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from POC3.core.metrics import METRIC_METADATA

ALL_METRICS: list[str] = [m["name"] for m in METRIC_METADATA]

HEADER_FILL = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")

TICK_FILL = PatternFill(start_color="E2EFDA", end_color="E2EFDA", fill_type="solid")
TICK_FONT = Font(name="Calibri", size=11, bold=True, color="1E7145")

CROSS_FILL = PatternFill(start_color="FCE4D6", end_color="FCE4D6", fill_type="solid")
CROSS_FONT = Font(name="Calibri", size=11, bold=False, color="C00000")

DATA_FONT = Font(name="Calibri", size=11)
BOLD_FONT = Font(name="Calibri", size=11, bold=True)
THIN_BORDER = Border(
    left=Side(style="thin", color="D9D9D9"),
    right=Side(style="thin", color="D9D9D9"),
    top=Side(style="thin", color="D9D9D9"),
    bottom=Side(style="thin", color="D9D9D9"),
)

CENTER = Alignment(horizontal="center", vertical="center")
LEFT = Alignment(horizontal="left", vertical="center")


def _is_present(v: Any) -> bool:
    if v is None:
        return False
    s = str(v).strip()
    return s.upper() not in ("", "NONE", "N/A", "-", "0 CANDIDATES", "REJECTED ALL")


def _save_atomic(wb: openpyxl.Workbook, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    wb.save(str(tmp))
    os.replace(tmp, out_path)


def _extract_presence_from_pdf_xlsx(
    xlsx_path: Path,
    company: str,
    fy_year: str,
) -> tuple[dict[str, bool], dict[str, bool]]:
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    cons_present: dict[str, bool] = {}
    std_present: dict[str, bool] = {}

    for keyword, target in (("Consol", cons_present), ("Stand", std_present)):
        sname = next((s for s in wb.sheetnames if keyword in s), None)
        if not sname:
            continue
        ws = wb[sname]
        for row in ws.iter_rows(min_row=2, values_only=True):
            if not row or not row[0]:
                continue
            metric = str(row[0]).strip()
            target[metric] = _is_present(row[1])
    wb.close()
    return cons_present, std_present


def _write_presence_matrix_sheet(
    wb: openpyxl.Workbook,
    sheet_title: str,
    records: list[tuple[str, str, dict[str, bool]]],  # (company, fy_year, {metric: bool})
) -> None:
    ws = wb.create_sheet(title=sheet_title)
    ws.views.sheetView[0].showGridLines = True

    headers = ["Company Name", "FY", "Total Present"] + ALL_METRICS
    ws.append(headers)
    for cell in ws[1]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = THIN_BORDER
    ws.row_dimensions[1].height = 30
    ws.freeze_panes = "D2"

    for r_idx, (comp, fy, pmap) in enumerate(sorted(records, key=lambda x: (x[0].lower(), x[1])), start=2):
        present_count = sum(1 for m in ALL_METRICS if pmap.get(m, False))

        c1 = ws.cell(row=r_idx, column=1, value=comp)
        c1.font = DATA_FONT
        c1.alignment = LEFT
        c1.border = THIN_BORDER

        c2 = ws.cell(row=r_idx, column=2, value=fy)
        c2.font = DATA_FONT
        c2.alignment = CENTER
        c2.border = THIN_BORDER

        c3 = ws.cell(row=r_idx, column=3, value=present_count)
        c3.font = BOLD_FONT
        c3.alignment = CENTER
        c3.border = THIN_BORDER

        for col_idx, metric in enumerate(ALL_METRICS, start=4):
            present = pmap.get(metric, False)
            cell = ws.cell(row=r_idx, column=col_idx, value="✅" if present else "❌")
            cell.fill = TICK_FILL if present else CROSS_FILL
            cell.font = TICK_FONT if present else CROSS_FONT
            cell.alignment = CENTER
            cell.border = THIN_BORDER

    # Column widths
    ws.column_dimensions["A"].width = max((min(len(str(r[0])), 36) for r in records), default=18) + 4
    ws.column_dimensions["B"].width = 10
    ws.column_dimensions["C"].width = 14
    for col_idx, metric in enumerate(ALL_METRICS, start=4):
        letter = get_column_letter(col_idx)
        ws.column_dimensions[letter].width = max(min(len(metric) + 2, 18), 11)


def build_company_megasheet(
    company: str,
    pdf_xlsx_entries: list[tuple[str, Path]],  # list of (fy_year, xlsx_path)
    out_path: Path,
) -> Path:
    """Build Tier 2 Per-Company Megasheet (Consolidated & Standalone ✅/❌ presence matrices)."""
    cons_records: list[tuple[str, str, dict[str, bool]]] = []
    std_records: list[tuple[str, str, dict[str, bool]]] = []
    for fy_year, xp in sorted(pdf_xlsx_entries):
        if not xp.exists():
            continue
        c_map, s_map = _extract_presence_from_pdf_xlsx(xp, company, fy_year)
        cons_records.append((company, fy_year, c_map))
        std_records.append((company, fy_year, s_map))

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    _write_presence_matrix_sheet(wb, "Consolidated", cons_records)
    _write_presence_matrix_sheet(wb, "Standalone", std_records)
    _save_atomic(wb, out_path)
    return out_path


def build_global_master_sheets(
    completed_entries: list[tuple[str, str, Path]],  # list of (company, fy_year, xlsx_path)
    output_root: Path,
) -> tuple[Path, Path]:
    """Build Tier 3 Global Master Sheets (✅/❌ presence matrices across all companies & years):
    - `<output_root>/final_extractions_consolidated.xlsx`
    - `<output_root>/final_extractions_standalone.xlsx`
    """
    cons_records: list[tuple[str, str, dict[str, bool]]] = []
    std_records: list[tuple[str, str, dict[str, bool]]] = []
    for company, fy_year, xp in sorted(completed_entries):
        if not xp.exists():
            continue
        try:
            c_map, s_map = _extract_presence_from_pdf_xlsx(xp, company, fy_year)
            cons_records.append((company, fy_year, c_map))
            std_records.append((company, fy_year, s_map))
        except Exception:
            continue

    cons_path = output_root / "final_extractions_consolidated.xlsx"
    wb_c = openpyxl.Workbook()
    wb_c.remove(wb_c.active)
    _write_presence_matrix_sheet(wb_c, "Consolidated", cons_records)
    _save_atomic(wb_c, cons_path)

    std_path = output_root / "final_extractions_standalone.xlsx"
    wb_s = openpyxl.Workbook()
    wb_s.remove(wb_s.active)
    _write_presence_matrix_sheet(wb_s, "Standalone", std_records)
    _save_atomic(wb_s, std_path)

    return cons_path, std_path
