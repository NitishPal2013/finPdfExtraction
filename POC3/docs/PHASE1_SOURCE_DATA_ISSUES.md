# Phase 1 Source Folder Data Integrity Issues (`Complete Annual Reports`)

During visual verification and the full 37-batch Cover-Identity Sweep across `1,813` Phase 1 PDFs, we identified **wrong-company PDFs, wrong-fiscal-year PDFs, partial/errata PDFs, and missing `.pdf` files** in the source Google Drive folder (`MyDrive/Complete Annual Reports`).

To protect precision, **zero values were retained or extracted from mismatched reports**. All existing non-null slots on mismatched source PDFs (`42` files below + `Bosch Ltd/19.pdf`) are cleared to `null` until valid source annual reports are uploaded.

---

## 1. Wrong Company / Wrong Year / Subsidiary-Bundle Source PDFs (`42` confirmed `PDF_MISMATCH` files)

| Source Folder Path | Labelled FY | Issue Type | Actual Document Found in PDF |
|---|---|---|---|
| `Adani Wilmar Ltd/24.pdf` | FY24 | Wrong Company | **Adani Power Ltd** Annual Report FY24 *(byte-identical to `Adani Power Ltd/24.pdf`)* |
| `Adani Wilmar Ltd/25.pdf` | FY25 | Wrong Company | **Adani Power Ltd** Annual Report FY25 *(byte-identical to `Adani Power Ltd/25.pdf`)* |
| `Affle (India) Ltd/24.pdf` | FY24 | Wrong Company | **BASF India Limited** Annual Report FY23-24 |
| `Affle (India) Ltd/25.pdf` | FY25 | Wrong Company | **BASF India Limited** Annual Report FY24-25 |
| `Alembic Pharmaceuticals Ltd/23.pdf` | FY23 | Wrong Company | **Coromandel International Limited** Integrated Annual Report FY22-23 |
| `Archean Chemical Inds. Ltd/22.pdf` | FY22 | Wrong Year | **Archean Chemical** 12th Annual Report **FY20-21** (`FY21`) |
| `B L S International Services Ltd/13.pdf` | FY13 | Wrong Company | **Blue Star Ltd** Annual Report FY13 *(CIN `L28920MH1949PLC006870`)* |
| `B L S International Services Ltd/14.pdf` | FY14 | Wrong Company | **Blue Star Ltd** Annual Report FY14 *(CIN `L28920MH1949PLC006870`)* |
| `C E Info Systems Ltd/13.pdf` .. `21.pdf` *(9 files)* | FY13–FY21 | Wrong Company | **Central Bank of India** Annual Reports FY12-13 through FY20-21 |
| `C I E Automotive India Ltd/23.pdf` | FY23 | Wrong Year | **CIE Automotive India Ltd** Annual Report **FY2022** *(duplicate year)* |
| `C I E Automotive India Ltd/25.pdf` | FY25 | Subsidiary Bundle | **CIE Galfor S.A.U.** FY2025 subsidiary annual-report bundle *(not parent company)* |
| `Carborundum Universal Ltd/23.pdf` | FY23 | Wrong Year | **Carborundum Universal** 59th Annual Report **FY12-13** *(byte-identical to `/13.pdf`)* |
| `Century Textiles & Inds. Ltd/24.pdf` | FY24 | Wrong Company | **Century Plyboards (India) Limited** Annual Report FY23-24 |
| `Century Textiles & Inds. Ltd/25.pdf` | FY25 | Wrong Company | **Century Plyboards (India) Limited** Annual Report FY24-25 |
| `E I H Ltd/25.pdf` | FY25 | Wrong Company | **EFC (I) Limited** Integrated Annual Report FY24-25 |
| `Eicher Motors Ltd/15.pdf` | FY15 | Wrong Year | **Eicher Motors Ltd** **2014 Annual Report** (`FY14`) |
| `F D C Ltd/24.pdf` | FY24 | Wrong Company | **DLF Limited** Annual Report FY23-24 |
| `F S N E-Commerce Ventures Ltd/13.pdf` .. `21.pdf` *(9 files)* | FY13–FY21 | Wrong Company | **Firstsource Solutions Limited** Annual Reports FY13–FY21 *(scrip `532809`)* |
| `G M R Airports Infrastructure Ltd/13.pdf` | FY13 | Wrong Company | **Fortis Healthcare Limited** 17th Annual Report FY13 |
| `G M R Airports Infrastructure Ltd/22.pdf` | FY22 | Wrong Company | **Fortis Healthcare Limited** Annual Report FY22 |
| `G M R Airports Infrastructure Ltd/25.pdf` | FY25 | Wrong Company | **AFCONS Infrastructure Limited** Annual Report FY25 |
| `Glaxosmithkline Pharmaceuticals Ltd/14.pdf` | FY14 | Duplicate 15M Period | **GlaxoSmithKline** 15-month report ended 31 Mar 2015 *(duplicate of `/15.pdf`; FY14 cleared)* |
| `Grindwell Norton Ltd/22.pdf` | FY22 | Wrong Year | **Grindwell Norton** Annual Report **FY22-23** *(byte-identical to `/23.pdf`)* |
| `Gujarat Pipavav Port Ltd/14.pdf` | FY14 | Wrong Year | **Gujarat Pipavav Port Ltd** **FY2013** *(duplicate of `/13.pdf`)* |
| `H B L Power Systems Ltd/24.pdf` | FY24 | Wrong Company | **TD Power Systems Limited** Annual Report FY23-24 |
| `H B L Power Systems Ltd/25.pdf` | FY25 | Wrong Company | **TD Power Systems Limited** Annual Report FY24-25 |

---

## 2. Partial / Truncated Source PDFs (`2` files)
- `Bosch Ltd/19.pdf` (`FY19`): Truncated 25-page **AGM Notice only** (no Directors' Report, MD&A, or financial statements).
- `Data Patterns (India) Ltd/22.pdf` (`FY22`): **Errata letter** to the FY22 annual report rather than full report *(correct company/year; thin source evidence)*.

---

## 3. Missing Source PDFs (`.pdf.status` Stub Only — `4` files)
These folders had only a `.pdf.status` (`FINALIZING`) marker instead of the `.pdf` source file during extraction:
- `Allcargo Logistics Ltd/23` (`FY23`)
- `Divi'S Laboratories Ltd/16` (`FY16`)
- `Elgi Equipments Ltd/16` (`FY16`)
- `Grindwell Norton Ltd/16` (`FY16`)

---

*If corrected PDFs are uploaded for any of these files later, we can re-extract just those company-years without re-running the rest of Phase 1.*
