#!/usr/bin/env python3
"""
pdf2md: batch-convert scientific-article PDFs to Markdown with extracted figures.

Local and LLM-free. Default engine is PyMuPDF4LLM with the PyMuPDF Layout model
(small ONNX model, CPU only, no downloads at run time). Optional engine: Docling.

    python pdf2md.py INPUT [-o OUTPUT] [options]

INPUT is a PDF file or a folder of PDFs. For each paper you get:

    OUTPUT/<paper-name>/<paper-name>.md
    OUTPUT/<paper-name>/figures/p004-01.png   (linked from the .md)

Run `python pdf2md.py -h` for all options.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import csv
import datetime as dt
import os
import re
import shutil
import sys
import time
import traceback
from pathlib import Path

__version__ = "0.1.0"

IMG_LINK_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
PICTURE_TEXT_RE = re.compile(
    r"\n*\*\*----- Start of picture text -----\*\*.*?\*\*----- End of picture text -----\*\*\n*"
    r"|\n*<!-- Start of picture text -->.*?<!-- End of picture text -->\n*",
    re.S,
)


# --------------------------------------------------------------------------- helpers
def safe_name(stem: str, maxlen: int = 80) -> str:
    """Filesystem- and Markdown-safe folder/file name (no spaces)."""
    s = re.sub(r"[^\w.\-]+", "_", stem, flags=re.UNICODE).strip("._")
    s = re.sub(r"_+", "_", s)
    return (s[:maxlen].rstrip("._") or "paper")


def png_size(path: Path) -> tuple[int, int]:
    try:
        with open(path, "rb") as f:
            head = f.read(24)
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    except OSError:
        pass
    try:
        import pymupdf

        pix = pymupdf.Pixmap(str(path))
        return pix.width, pix.height
    except Exception:
        return (10**6, 10**6)  # unknown: keep


def front_matter(pdf: Path, n_pages: int, engine: str, title: str | None) -> str:
    def q(v: str) -> str:
        return '"' + str(v).replace("\\", "/").replace('"', "'") + '"'

    lines = ["---"]
    if title:
        lines.append(f"title: {q(title)}")
    lines += [
        f"source: {q(pdf.name)}",
        f"pages: {n_pages}",
        f"converter: {q(f'pdf2md {__version__} ({engine})')}",
        f"converted: {dt.date.today().isoformat()}",
        "---",
        "",
    ]
    return "\n".join(lines)


def tidy_figures(md: str, paper_dir: Path, min_px: int) -> tuple[str, int]:
    """Rename figure files to p<page>-<n>.png, drop tiny images (logos, icons),
    and make every image link relative to the .md file."""
    fig_dir = paper_dir / "figures"
    renamed: dict[str, str | None] = {}
    counters: dict[str, int] = {}

    def fix(m: re.Match) -> str:
        alt, link = m.group(1), m.group(2).strip()
        if link.startswith(("http://", "https://", "data:")):
            return m.group(0)
        key = link
        if key not in renamed:
            src = Path(link.replace("%20", " "))
            if not src.is_absolute():
                src = paper_dir / src
            if not src.exists():
                cand = fig_dir / Path(link).name
                src = cand if cand.exists() else src
            if not src.exists():
                renamed[key] = link  # leave untouched
            else:
                w, h = png_size(src)
                if min(w, h) < min_px:
                    src.unlink(missing_ok=True)
                    renamed[key] = None
                else:
                    pm = re.search(r"-(\d{4})-\d+\.\w+$", src.name)
                    page = f"p{int(pm.group(1)):03d}" if pm else "img"
                    counters[page] = counters.get(page, 0) + 1
                    new = fig_dir / f"{page}-{counters[page]:02d}{src.suffix.lower()}"
                    if src.resolve() != new.resolve():
                        fig_dir.mkdir(exist_ok=True)
                        shutil.move(str(src), new)
                    renamed[key] = f"figures/{new.name}"
        target = renamed[key]
        if target is None:
            return ""
        return f"![{alt or 'Figure'}]({target})"

    md = IMG_LINK_RE.sub(fix, md)
    n = sum(1 for v in renamed.values() if v and v.startswith("figures/"))
    # remove leftovers that were never linked
    if fig_dir.exists():
        linked = {Path(v).name for v in renamed.values() if v}
        for f in fig_dir.iterdir():
            if f.name not in linked:
                f.unlink(missing_ok=True)
        if not any(fig_dir.iterdir()):
            fig_dir.rmdir()
    return md, n


def clean_md(md: str) -> str:
    md = PICTURE_TEXT_RE.sub("\n\n", md)
    md = re.sub(r"[ \t]+\n", "\n", md)        # trailing spaces
    md = re.sub(r"\n{3,}", "\n\n", md)        # blank-line runs
    return md.strip() + "\n"


# --------------------------------------------------------------------------- engines
def convert_pymupdf(pdf: Path, paper_dir: Path, opts: dict) -> tuple[str, int, str | None]:
    import pymupdf
    import pymupdf.layout  # noqa: F401  (activates the layout model; must precede pymupdf4llm)
    import pymupdf4llm

    doc = pymupdf.open(pdf)
    n_pages = doc.page_count
    title = (doc.metadata or {}).get("title") or None
    old = os.getcwd()
    os.chdir(paper_dir)  # image links come out relative to cwd
    try:
        md = pymupdf4llm.to_markdown(
            doc,
            write_images=not opts["no_figures"],
            image_path="figures",
            image_format="png",
            dpi=opts["dpi"],
            filename=paper_dir.name,
            header=False,          # drop running page headers
            footer=False,          # drop running page footers
            force_text=False,      # no OCR'd text dump inside figures
            use_ocr=opts["ocr"],
            page_separators=opts["page_breaks"],
        )
    finally:
        os.chdir(old)
    doc.close()
    return md, n_pages, title


_DOCLING = None


def convert_docling(pdf: Path, paper_dir: Path, opts: dict) -> tuple[str, int, str | None]:
    global _DOCLING
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption
    from docling_core.types.doc import ImageRefMode

    if _DOCLING is None:  # build once per worker process
        po = PdfPipelineOptions()
        po.do_ocr = opts["ocr"]
        po.do_table_structure = True
        po.do_formula_enrichment = opts["formulas"]
        po.generate_picture_images = not opts["no_figures"]
        po.images_scale = opts["dpi"] / 72.0
        _DOCLING = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=po)})
    res = _DOCLING.convert(str(pdf))
    doc = res.document
    md_path = paper_dir / f"{paper_dir.name}.md"
    if opts["no_figures"]:
        md = doc.export_to_markdown(image_mode=ImageRefMode.PLACEHOLDER)
    else:
        doc.save_as_markdown(md_path, artifacts_dir=Path("figures"), image_mode=ImageRefMode.REFERENCED)
        md = md_path.read_text(encoding="utf-8")
        # Docling names images image_000003_<hash>.png without page numbers; add them.
        for i, pic in enumerate(doc.pictures):
            if pic.prov:
                md = md.replace(f"image_{i:06d}_", f"x-{pic.prov[0].page_no:04d}-{i:02d}_", 1)
        fig = paper_dir / "figures"
        if fig.exists():
            for f in fig.iterdir():
                m = re.match(r"image_(\d{6})_", f.name)
                if m:
                    i = int(m.group(1))
                    pno = doc.pictures[i].prov[0].page_no if i < len(doc.pictures) and doc.pictures[i].prov else 0
                    f.rename(fig / (f"x-{pno:04d}-{i:02d}_" + f.name[m.end():]))
        md = re.sub(r"(figures/x-\d{4}-\d{2})_[0-9a-f]+(\.png)", r"\1\2", md)
        if fig.exists():
            for f in fig.iterdir():
                g = re.sub(r"(x-\d{4}-\d{2})_[0-9a-f]+(\.png)$", r"\1\2", f.name)
                if g != f.name:
                    f.rename(fig / g)
    title = None
    for t in doc.texts:
        if getattr(t, "label", None) and str(t.label).endswith("title"):
            title = t.text
            break
    return md, doc.num_pages(), title


ENGINES = {"pymupdf": convert_pymupdf, "docling": convert_docling}


# --------------------------------------------------------------------------- worker
def convert_one(pdf: str, out_root: str, opts: dict) -> dict:
    pdf_p = Path(pdf).resolve()
    name = safe_name(pdf_p.stem)
    paper_dir = Path(out_root).resolve() / name
    md_file = paper_dir / f"{name}.md"
    rec = {"pdf": str(pdf_p), "markdown": str(md_file), "status": "", "pages": "", "figures": "", "seconds": "", "error": ""}

    if md_file.exists() and not opts["force"]:
        rec["status"] = "skipped (exists)"
        return rec

    t0 = time.perf_counter()
    try:
        if paper_dir.exists():
            shutil.rmtree(paper_dir / "figures", ignore_errors=True)
        paper_dir.mkdir(parents=True, exist_ok=True)
        md, n_pages, title = ENGINES[opts["engine"]](pdf_p, paper_dir, opts)
        md = clean_md(md)
        md, n_fig = tidy_figures(md, paper_dir, opts["min_figure_px"]) if not opts["no_figures"] else (md, 0)
        md = clean_md(md)
        if not opts["no_front_matter"]:
            md = front_matter(pdf_p, n_pages, opts["engine"], title) + md
        md_file.write_text(md, encoding="utf-8")
        if opts["html"]:
            write_html(md, paper_dir / f"{name}.html", title or pdf_p.stem)
        rec.update(status="ok", pages=n_pages, figures=n_fig)
    except Exception as e:  # keep the batch going
        rec.update(status="failed", error=f"{type(e).__name__}: {e}")
        if opts["verbose"]:
            traceback.print_exc()
    rec["seconds"] = f"{time.perf_counter() - t0:.1f}"
    return rec


def write_html(md: str, path: Path, title: str) -> None:
    try:
        import markdown  # pip install markdown
    except ImportError:
        raise RuntimeError("--html needs the 'markdown' package: pip install markdown")
    body = markdown.markdown(re.sub(r"\A---\n.*?\n---\n", "", md, flags=re.S), extensions=["tables", "fenced_code"])
    css = ("body{max-width:52rem;margin:2rem auto;padding:0 1rem;font:16px/1.55 system-ui,sans-serif}"
           "img{max-width:100%}table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:.2rem .4rem}")
    path.write_text(f"<!doctype html><meta charset=utf-8><title>{title}</title><style>{css}</style>\n{body}", encoding="utf-8")


# --------------------------------------------------------------------------- CLI
def find_pdfs(inp: Path, recursive: bool) -> list[Path]:
    if inp.is_file():
        return [inp]
    pattern = "**/*" if recursive else "*"
    return sorted(p for p in inp.glob(pattern) if p.is_file() and p.suffix.lower() == ".pdf")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="pdf2md",
        description="Convert scientific PDFs to Markdown + figure images, locally and without LLMs.",
    )
    ap.add_argument("input", help="PDF file or folder of PDFs")
    ap.add_argument("-o", "--output", help="output folder (default: <input folder>/markdown)")
    ap.add_argument("-r", "--recursive", action="store_true", help="also convert PDFs in subfolders")
    ap.add_argument("-e", "--engine", choices=sorted(ENGINES), default="pymupdf",
                    help="pymupdf (default; fast, CPU) or docling (slower, needs `pip install docling`)")
    ap.add_argument("-j", "--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2),
                    help="papers converted in parallel (default: half your CPU cores)")
    ap.add_argument("-f", "--force", action="store_true", help="re-convert papers that already have output")
    ap.add_argument("--dpi", type=int, default=150, help="figure resolution (default 150)")
    ap.add_argument("--min-figure-px", type=int, default=100,
                    help="drop images whose shorter side is below this many pixels, e.g. logos (default 100)")
    ap.add_argument("--no-figures", action="store_true", help="text only, no figure images")
    ap.add_argument("--ocr", action="store_true",
                    help="OCR pages without a text layer (scans). Off by default: born-digital PDFs don't need it")
    ap.add_argument("--formulas", action="store_true", help="docling only: convert equations to LaTeX (slow on CPU)")
    ap.add_argument("--page-breaks", action="store_true", help="pymupdf only: mark page boundaries in the Markdown")
    ap.add_argument("--html", action="store_true", help="also write an .html next to each .md (needs `pip install markdown`)")
    ap.add_argument("--no-front-matter", action="store_true", help="omit the YAML header (title, source, pages)")
    ap.add_argument("-v", "--verbose", action="store_true", help="print full tracebacks on failures")
    ap.add_argument("--version", action="version", version=f"pdf2md {__version__}")
    a = ap.parse_args(argv)

    inp = Path(a.input).expanduser()
    if not inp.exists():
        ap.error(f"not found: {inp}")
    out = Path(a.output).expanduser() if a.output else (inp.parent if inp.is_file() else inp) / "markdown"
    out.mkdir(parents=True, exist_ok=True)
    pdfs = [p for p in find_pdfs(inp, a.recursive) if out.resolve() not in p.resolve().parents]
    if not pdfs:
        print(f"No PDFs found in {inp}")
        return 1

    opts = dict(engine=a.engine, force=a.force, dpi=a.dpi, min_figure_px=a.min_figure_px, no_figures=a.no_figures,
                ocr=a.ocr, formulas=a.formulas, page_breaks=a.page_breaks, html=a.html,
                no_front_matter=a.no_front_matter, verbose=a.verbose)
    jobs = max(1, min(a.jobs, len(pdfs)))
    print(f"pdf2md {__version__}: {len(pdfs)} PDF(s) -> {out}  [engine={a.engine}, jobs={jobs}]")

    t0, results = time.perf_counter(), []
    if jobs == 1:
        it = (convert_one(str(p), str(out), opts) for p in pdfs)
    else:
        pool = cf.ProcessPoolExecutor(max_workers=jobs)
        futs = [pool.submit(convert_one, str(p), str(out), opts) for p in pdfs]
        it = (f.result() for f in cf.as_completed(futs))
    for i, r in enumerate(it, 1):
        results.append(r)
        extra = f"{r['pages']} p, {r['figures']} fig, {r['seconds']} s" if r["status"] == "ok" else r["error"] or ""
        print(f"[{i}/{len(pdfs)}] {r['status']:<16} {Path(r['pdf']).name}  {extra}", flush=True)
    if jobs > 1:
        pool.shutdown()

    with open(out / "pdf2md_log.csv", "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["time", *results[0].keys()])
        if f.tell() == 0:
            w.writeheader()
        now = dt.datetime.now().isoformat(timespec="seconds")
        for r in results:
            w.writerow({"time": now, **r})

    n_ok = sum(r["status"] == "ok" for r in results)
    n_fail = sum(r["status"] == "failed" for r in results)
    print(f"Done in {time.perf_counter() - t0:.0f} s: {n_ok} converted, "
          f"{len(results) - n_ok - n_fail} skipped, {n_fail} failed. Log: {out / 'pdf2md_log.csv'}")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
