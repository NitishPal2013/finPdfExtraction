# Phase 1 Source Folder Data Integrity Issues (`Complete Annual Reports`)

During visual verification across `1,038` Phase 1 PDFs, we identified **wrong-company PDFs, wrong-fiscal-year PDFs, truncated/partial PDFs, and missing `.pdf` files** in the source Google Drive folder (`MyDrive/Complete Annual Reports`).

To protect precision, **zero values were fabricated or extracted from mismatched reports**. All affected slots remain safely null until the correct source annual reports are uploaded.

---

## 1. Wrong Company / Wrong Year / Truncated Source PDFs (`21` flagged in patch audit + `1` extra BASF swap)

| Source Folder Path | Labelled FY | Issue Type | Actual Document Found in PDF |
|---|---|---|---|
| `Affle (India) Ltd/24.pdf` | FY24 | Wrong Company | **BASF India Limited** Annual Report FY23-24 |
| `Affle (India) Ltd/25.pdf` | FY25 | Wrong Company | **BASF India Limited** Annual Report FY24-25 *(flagged in prior audit)* |
| `Alembic Pharmaceuticals Ltd/23.pdf` | FY23 | Wrong Company | **Coromandel International Limited** Integrated Annual Report FY22-23 |
| `Archean Chemical Inds. Ltd/22.pdf` | FY22 | Wrong Year | **Archean Chemical** 12th Annual Report **FY20-21** (`FY21`) |
| `Bosch Ltd/19.pdf` | FY19 | Partial PDF | Truncated 25-page **AGM Notice only** (no Directors' Report, MD&A, or financials) |
| `C E Info Systems Ltd/14.pdf` | FY14 | Wrong Company | **Central Bank of India** Annual Report FY13-14 |
| `C E Info Systems Ltd/15.pdf` | FY15 | Wrong Company | **Central Bank of India** Annual Report FY14-15 |
| `C E Info Systems Ltd/21.pdf` | FY21 | Wrong Company | **Central Bank of India** Annual Report FY20-21 |
| `Carborundum Universal Ltd/23.pdf` | FY23 | Wrong Year | **Carborundum Universal** 59th Annual Report **FY12-13** (`FY13`) |
| `Century Textiles & Inds. Ltd/24.pdf` | FY24 | Wrong Company | **Century Plyboards (India) Limited** Annual Report FY23-24 |
| `Century Textiles & Inds. Ltd/25.pdf` | FY25 | Wrong Company | **Century Plyboards (India) Limited** Annual Report FY24-25 |
| `E I H Ltd/25.pdf` | FY25 | Wrong Company | **EFC (I) Limited** Integrated Annual Report FY24-25 |
| `F D C Ltd/24.pdf` | FY24 | Wrong Company | **DLF Limited** Annual Report FY23-24 |
| `F S N E-Commerce Ventures Ltd/15.pdf` | FY15 | Wrong Company | **Firstsource Solutions Limited** Annual Report FY14-15 |
| `F S N E-Commerce Ventures Ltd/16.pdf` | FY16 | Wrong Company | **Firstsource Solutions Limited** Annual Report FY15-16 |
| `F S N E-Commerce Ventures Ltd/18.pdf` | FY18 | Wrong Company | **Firstsource Solutions Limited** Annual Report FY17-18 |
| `F S N E-Commerce Ventures Ltd/19.pdf` | FY19 | Wrong Company | **Firstsource Solutions Limited** Annual Report FY18-19 |
| `F S N E-Commerce Ventures Ltd/20.pdf` | FY20 | Wrong Company | **Firstsource Solutions Limited** Annual Report FY19-20 |
| `F S N E-Commerce Ventures Ltd/21.pdf` | FY21 | Wrong Company | **Firstsource Solutions Limited** Annual Report FY20-21 |
| `Grindwell Norton Ltd/22.pdf` | FY22 | Wrong Year | **Grindwell Norton** 73rd Annual Report **FY22-23** (`FY23`) |
| `H B L Power Systems Ltd/24.pdf` | FY24 | Wrong Company | **TD Power Systems Limited** Annual Report FY23-24 |
| `H B L Power Systems Ltd/25.pdf` | FY25 | Wrong Company | **TD Power Systems Limited** Annual Report FY24-25 |

---

## 2. Missing Source PDFs (`.pdf.status` Stub Only — `4` files)

These folders had only a `.pdf.status` (`FINALIZING`) marker instead of the `.pdf` source file during extraction:
- `Allcargo Logistics Ltd/23` (`FY23`)
- `Divi'S Laboratories Ltd/16` (`FY16`)
- `Elgi Equipments Ltd/16` (`FY16`)
- `Grindwell Norton Ltd/16` (`FY16`)

---

*If the client provides the corrected PDFs for any of these 26 company-years, we can run extraction cleanly on just those files without touching the rest of Phase 1.*
