# pdf2md: scientific PDFs to Markdown, locally, no LLM tokens

Converts a folder of (born-digital) research articles into clean Markdown with
headings, two-column reading order, tables as Markdown tables, and every figure
saved as a PNG linked from the text. Runs on a normal laptop CPU, about
**0.3 to 0.6 s per page**, and uses no LLM or cloud service.

```
LitPDFs/
  Gilardi et al. - 2023 - ChatGPT outperforms....pdf
  markdown/                                   <- created
    Gilardi_et_al._-_2023_-_ChatGPT_outperforms.../
      Gilardi_et_al._-_2023_-_ChatGPT_outperforms....md
      figures/p002-01.png                     <- p<page>-<n>.png
    pdf2md_log.csv                            <- one row per paper per run
```

## Install (once, Windows with Anaconda)

Open **Anaconda Prompt** and run:

```bat
conda create -n pdf2md python=3.12 -y
conda activate pdf2md
pip install -r "C:\path\to\pdf2md\requirements.txt"
```

## Use

```bat
conda activate pdf2md
python pdf2md.py "C:\path\to\LitPDFs"                 :: writes to LitPDFs\markdown
python pdf2md.py "C:\path\to\LitPDFs" -o D:\md -r      :: other output folder, include subfolders
python pdf2md.py paper.pdf --html                      :: one file, also an .html
```

Or drag a folder onto `pdf2md.bat`.

Re-running only converts new PDFs (existing output is skipped; `-f` forces).
Papers that fail are listed and logged; the batch keeps going.

| Option | What it does |
|---|---|
| `-o DIR` | output folder (default `<input>\markdown`) |
| `-r` | include subfolders |
| `-j N` | papers in parallel (default: half your cores) |
| `-f` | re-convert even if output exists |
| `--html` | also write HTML (needs `markdown`) |
| `--dpi 200` | sharper figures (default 150) |
| `--min-figure-px 100` | drops images smaller than this (publisher logos, icons) |
| `--no-figures` | text only |
| `--ocr` | OCR pages with no text layer (scanned PDFs) |
| `--page-breaks` | mark page boundaries |
| `--no-front-matter` | omit the YAML header (title, source file, pages) |
| `-e docling` | use Docling instead (see below) |
| `--formulas` | with Docling: equations as LaTeX (slow on CPU) |

## Why PyMuPDF4LLM (+ PyMuPDF Layout) as the default

Tested on 5 born-digital research papers (82 pages: PNAS, ACL, NeurIPS-style and two journal layouts):

| Engine | Time for 82 pages (4-core CPU) | Notes |
|---|---|---|
| **PyMuPDF4LLM + Layout** | **25 s** (2 parallel jobs) | Correct headings, column order, authors, tables; figures cropped cleanly incl. vector plots. No downloads at run time. |
| Docling 2.158 (OCR off) | ~250 s | Similar text quality; misplaced an author/email block; heavier install (PyTorch). Best option if you want LaTeX equations. |
| Marker 2.2 | ~105 s | Turned a bar chart into a garbage table and saved no figure files in our run; model weights have a non-commercial-style licence. |
| MinerU / GROBID | not run | MinerU is the slowest on CPU in published benchmarks; GROBID gives TEI-XML aimed at references/metadata, not Markdown with figures. |

Known limits of the default engine:
- Equations are kept as text where the PDF has text, and display equations the layout
  model detects are saved as small images. Use `-e docling --formulas` if you need LaTeX.
- Multi-panel figures are sometimes split into one PNG per panel.
- Licence: PyMuPDF is AGPL-3.0 (free for personal/research use; fine for a local tool).
