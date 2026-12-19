#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pdf_to_images.py — render PDF pages to PNG / JPG images with PyMuPDF.

Stage 3 of the doc-image-batch skill. Turns PDF pages into crisp raster images
for visual inspection, slides, thumbnails or OCR follow-up. Supports page
ranges ("1-5,8,12-"), custom DPI, PNG or JPG output, recursive folder input,
and writes `pages_manifest.json`.

Examples
--------
    # All pages at 150 DPI -> out/pages/page_001.png ...
    python scripts/pdf_to_images.py report.pdf --dpi 150 --out out/pages

    # Only pages 1-5 as JPEG at 200 DPI
    python scripts/pdf_to_images.py deck.pdf --pages 1-5 --dpi 200 --format jpg -o out/pages

    # Every PDF in a folder (recursive), 100 DPI
    python scripts/pdf_to_images.py docs/ --recursive --dpi 100 -o out/pages

    # Machine-readable manifest on stdout
    python scripts/pdf_to_images.py report.pdf -o out/pages --json
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_NAME = "pdf_to_images.py"
SCRIPT_VERSION = "1.0.0"
GENERATOR = "doc-image-batch/pdf_to_images.py"

# Sane DPI bounds so a typo cannot allocate a multi-gigabyte pixmap.
MIN_DPI, MAX_DPI = 36, 600

_JSON_MODE = False


def log(msg: str) -> None:
    stream = sys.stderr if _JSON_MODE else sys.stdout
    print(f"[pdf_to_images] {msg}", file=stream, flush=True)


def warn(msg: str) -> None:
    print(f"[pdf_to_images] WARNING: {msg}", file=sys.stderr, flush=True)


def die(msg: str, code: int = 2) -> "NoReturn":  # type: ignore[name-defined]
    print(f"[pdf_to_images] ERROR: {msg}", file=sys.stderr, flush=True)
    raise SystemExit(code)


def open_pymupdf():
    """Import PyMuPDF, preferring the modern `pymupdf` module name."""
    try:
        import pymupdf  # type: ignore
        return pymupdf
    except Exception:
        pass
    try:
        import fitz  # type: ignore
        return fitz
    except Exception as exc:  # pragma: no cover
        die(f"PyMuPDF is not installed in this Python environment ({exc}). Run: bash scripts/install.sh")


# --------------------------------------------------------------------------- #
# Page range parsing
# --------------------------------------------------------------------------- #
def parse_pages(spec: str, page_count: int) -> List[int]:
    """Parse a 1-indexed page spec like 'all', '1-5', '1-3,7,10-' into sorted unique pages.

    Out-of-range pages are clamped / dropped with a warning on stderr.
    """
    spec = (spec or "all").strip().lower()
    if spec in ("all", "*", ""):
        return list(range(1, page_count + 1))

    pages: List[int] = []
    for chunk in spec.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "-" in chunk or ":" in chunk:
            sep = "-" if "-" in chunk else ":"
            left, _, right = chunk.partition(sep)
            left = left.strip()
            right = right.strip()
            try:
                start = int(left) if left else 1
                end = int(right) if right else page_count
            except ValueError:
                raise ValueError(f"invalid page range: '{chunk}'")
            if start > end:
                raise ValueError(f"page range start > end: '{chunk}'")
            for n in range(start, end + 1):
                if 1 <= n <= page_count:
                    pages.append(n)
                else:
                    warn(f"page {n} is outside 1..{page_count}, skipped")
        else:
            try:
                n = int(chunk)
            except ValueError:
                raise ValueError(f"invalid page number: '{chunk}'")
            if 1 <= n <= page_count:
                pages.append(n)
            else:
                warn(f"page {n} is outside 1..{page_count}, skipped")

    # De-duplicate while keeping order, then sort ascending.
    return sorted(set(pages))


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def render_pdf(
    pdf_path: Path,
    target_dir: Path,
    pages_spec: str,
    dpi: int,
    fmt: str,
    quality: int,
    prefix: str,
    skip_existing: bool,
    mu: Any,
) -> Tuple[Dict[str, Any], int]:
    """Render one PDF. Returns (record, number_of_pages_rendered)."""
    t0 = time.time()
    record: Dict[str, Any] = {
        "input": str(pdf_path),
        "output_dir": None,
        "status": "ok",
        "page_count": 0,
        "pages_requested": pages_spec,
        "pages": [],
        "error": None,
        "elapsed_ms": 0,
    }
    try:
        doc = mu.open(str(pdf_path))
        if getattr(doc, "needs_pass", False) or getattr(doc, "is_encrypted", False):
            try:
                if not doc.authenticate(""):
                    raise RuntimeError("PDF is password-protected")
            except RuntimeError:
                raise
            except Exception:
                raise RuntimeError("PDF is encrypted / password-protected")
        page_count = int(doc.page_count)
        record["page_count"] = page_count
        if page_count == 0:
            raise RuntimeError("PDF has no pages")

        target_dir.mkdir(parents=True, exist_ok=True)
        record["output_dir"] = str(target_dir)

        try:
            pages = parse_pages(pages_spec, page_count)
        except ValueError as exc:
            raise RuntimeError(str(exc))
        if not pages:
            raise RuntimeError(f"no valid pages selected from '{pages_spec}' (PDF has {page_count} pages)")

        ext = "jpg" if fmt == "jpg" else fmt
        for page_no in pages:
            filename = f"{prefix}{page_no:0{max(3, len(str(page_count)))}d}.{ext}"
            dest = target_dir / filename
            if skip_existing and dest.exists():
                record["pages"].append({
                    "page": page_no,
                    "file": filename,
                    "width": None,
                    "height": None,
                    "bytes": dest.stat().st_size,
                    "skipped": True,
                })
                continue

            page = doc.load_page(page_no - 1)
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            width, height = int(pix.width), int(pix.height)

            if fmt == "png":
                pix.save(str(dest))
            else:
                # JPEG (or other opaque format): encode through Pillow with quality control.
                try:
                    from PIL import Image  # type: ignore
                except Exception as exc:
                    raise RuntimeError(f"Pillow is required for --format {fmt} ({exc})")
                img = Image.frombytes("RGB", (width, height), pix.samples)
                if fmt == "jpg":
                    img.save(str(dest), format="JPEG", quality=quality, optimize=True)
                elif fmt == "webp":
                    img.save(str(dest), format="WEBP", quality=quality, method=4)
                else:
                    img.save(str(dest))

            record["pages"].append({
                "page": page_no,
                "file": filename,
                "width": width,
                "height": height,
                "bytes": dest.stat().st_size,
                "dpi": dpi,
                "skipped": False,
            })
        doc.close()
    except Exception as exc:
        record["status"] = "error"
        record["error"] = f"{type(exc).__name__}: {exc}"
        try:
            doc.close()  # type: ignore[name-defined]
        except Exception:
            pass

    record["elapsed_ms"] = int((time.time() - t0) * 1000)
    return record, len([p for p in record["pages"] if not p.get("skipped")])


# --------------------------------------------------------------------------- #
# Input collection
# --------------------------------------------------------------------------- #
def collect_pdfs(inputs: List[str], recursive: bool) -> List[Path]:
    found: List[Path] = []
    for raw in inputs:
        p = Path(raw).expanduser()
        if not p.exists():
            die(f"input not found: {p}")
        if p.is_file():
            if p.suffix.lower() != ".pdf":
                warn(f"{p} is not a .pdf file, skipped")
                continue
            found.append(p)
        elif p.is_dir():
            if recursive:
                for root, dirs, names in os.walk(p):
                    dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                    for name in sorted(names):
                        if name.lower().endswith(".pdf") and not name.startswith("."):
                            found.append(Path(root) / name)
            else:
                for child in sorted(p.iterdir()):
                    if child.is_file() and child.suffix.lower() == ".pdf" and not child.name.startswith("."):
                        found.append(child)
        else:
            warn(f"{p} is neither a file nor a directory, skipped")
    # De-duplicate preserving order.
    seen = set()
    unique: List[Path] = []
    for p in found:
        key = str(p.resolve())
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=SCRIPT_NAME,
        description=(
            "Render PDF pages to PNG / JPG images with PyMuPDF and write "
            "pages_manifest.json. Single PDF -> images directly under --out; "
            "multiple PDFs or a folder -> one subfolder per PDF named after its stem."
        ),
        epilog=(
            "Page ranges are 1-indexed: 'all' (default), '1-5', '1,3,7-9', '4-'. "
            "Output files are named page_001.png, page_002.png, ... (see --prefix)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("inputs", nargs="+", help="One or more PDF files or folders")
    p.add_argument("-o", "--out", default="pages_out",
                   help="Output directory for images and pages_manifest.json (default: pages_out)")
    p.add_argument("-r", "--recursive", action="store_true",
                   help="Recurse into subfolders when an input is a directory")
    p.add_argument("--pages", default="all",
                   help="Pages to render: all (default), 1-5, 1,3,7-9, 4- (1-indexed)")
    p.add_argument("--dpi", type=int, default=150,
                   help=f"Render resolution in DPI, {MIN_DPI}-{MAX_DPI} (default: 150)")
    p.add_argument("--format", choices=["png", "jpg", "webp"], default="png",
                   help="Output image format (default: png)")
    p.add_argument("--quality", type=int, default=90,
                   help="Quality 1-100 for jpg / webp output (default: 90)")
    p.add_argument("--prefix", default="page_",
                   help="Filename prefix for rendered pages (default: page_)")
    p.add_argument("--skip-existing", action="store_true",
                   help="Keep existing page images instead of re-rendering them")
    p.add_argument("--json", action="store_true",
                   help="Print the manifest as JSON on stdout (progress goes to stderr)")
    p.add_argument("--version", action="version", version=f"%(prog)s {SCRIPT_VERSION}")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    global _JSON_MODE
    args = build_parser().parse_args(argv)
    _JSON_MODE = bool(args.json)

    started = time.time()
    if not (MIN_DPI <= args.dpi <= MAX_DPI):
        die(f"--dpi must be between {MIN_DPI} and {MAX_DPI} (got {args.dpi})")
    if not (1 <= args.quality <= 100):
        die("--quality must be between 1 and 100")
    prefix = args.prefix or "page_"

    mu = open_pymupdf()
    pdfs = collect_pdfs(args.inputs, args.recursive)
    if not pdfs:
        warn("no PDF files found")

    out_dir = Path(args.out).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    # Single PDF -> images directly in out_dir; multiple -> <out>/<stem>/.
    per_pdf_subdir = len(pdfs) > 1
    used_dirs: Dict[str, int] = {}

    records: List[Dict[str, Any]] = []
    total_pages = 0
    for idx, pdf in enumerate(pdfs, start=1):
        if per_pdf_subdir:
            sub = pdf.stem
            if sub in used_dirs:
                used_dirs[sub] += 1
                sub = f"{sub}_{used_dirs[sub]}"
            else:
                used_dirs[sub] = 1
            target_dir = out_dir / sub
        else:
            target_dir = out_dir
        rec, n = render_pdf(
            pdf, target_dir, args.pages, args.dpi, args.format,
            args.quality, prefix, args.skip_existing, mu,
        )
        records.append(rec)
        total_pages += n
        if rec["status"] == "ok":
            log(f"[{idx}/{len(pdfs)}] {pdf.name}: {n} page(s) -> {target_dir} "
                f"({rec['page_count']} pages in PDF, {args.dpi} DPI, {args.format})")
        else:
            warn(f"[{idx}/{len(pdfs)}] {pdf.name} FAILED: {rec['error']}")

    ok_count = sum(1 for r in records if r["status"] == "ok")
    error_count = len(records) - ok_count
    elapsed = round(time.time() - started, 3)

    manifest: Dict[str, Any] = {
        "generator": GENERATOR,
        "version": SCRIPT_VERSION,
        "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "out_dir": str(out_dir),
        "options": {
            "pages": args.pages,
            "dpi": args.dpi,
            "format": args.format,
            "quality": args.quality,
            "prefix": prefix,
            "recursive": args.recursive,
            "skip_existing": args.skip_existing,
        },
        "summary": {
            "total_pdfs": len(records),
            "ok": ok_count,
            "errors": error_count,
            "pages_rendered": total_pages,
            "elapsed_seconds": elapsed,
        },
        "pdfs": records,
    }
    manifest_file = out_dir / "pages_manifest.json"
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if _JSON_MODE:
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
    else:
        log(f"done: pdfs={len(records)} ok={ok_count} errors={error_count} "
            f"pages_rendered={total_pages} in {elapsed}s")
        log(f"manifest: {manifest_file}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        try:
            sys.stdout.close()
        finally:
            os._exit(0)
    except KeyboardInterrupt:
        print("\n[pdf_to_images] interrupted", file=sys.stderr)
        raise SystemExit(130)
