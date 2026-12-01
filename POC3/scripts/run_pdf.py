#!/usr/bin/env python3
"""
Clean CLI entry point for extracting a single PDF or single company directory.
Delegates directly to `POC3/core/extractor.py`.

Examples:
    source .nair/bin/activate
    python POC3/scripts/run_pdf.py --pdf "pdfs_small/3M India Ltd/13.pdf" --company "3M India Ltd" --year FY13 --l0-prescreen --l2-mode hybrid
    python POC3/scripts/run_pdf.py --company-dir "pdfs_small/3M India Ltd" --l0-prescreen --l2-mode hybrid
"""
from __future__ import annotations

import runpy
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

if __name__ == "__main__":
    extractor_script = Path(__file__).resolve().parents[1] / "core" / "extractor.py"
    runpy.run_path(str(extractor_script), run_name="__main__")
