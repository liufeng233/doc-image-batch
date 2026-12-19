#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""doc_to_md.py — batch convert documents to clean Markdown with MarkItDown.

Stage 2 of the doc-image-batch skill. Converts a single file or a whole folder
of PDF / Word / PowerPoint / Excel / HTML / CSV / TXT files into Markdown,
optionally extracts embedded images from PDFs, optionally merges everything
into one Markdown with a table of contents, and writes `doc_manifest.json`.

Per-file fault tolerance: a corrupt or unsupported file is recorded as an error
in the manifest and the rest of the batch keeps going (exit code stays 0).

Examples
--------
    # One file
    python scripts/doc_to_md.py report.pdf -o out/md

    # Whole folder (recursive), extract embedded PDF images
    python scripts/doc_to_md.py docs/ -o out/md --recursive --extract-images

    # Merge all converted docs into one Markdown with TOC
    python scripts/doc_to_md.py docs/ -o out/md --recursive --combine

    # Limit each document to 20,000 characters and re-use existing outputs
    python scripts/doc_to_md.py docs/ -o out/md --max-chars 20000 --skip-existing

    # Machine-readable summary on stdout
    python scripts/doc_to_md.py docs/ -o out/md --json
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_NAME = "doc_to_md.py"
SCRIPT_VERSION = "1.0.0"
GENERATOR = "doc-image-batch/doc_to_md.py"

SUPPORTED_EXTENSIONS = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".html", ".htm", ".csv", ".txt",
}

# Shown in --help and errors so users know what to install / expect.
EXTRAS_HINT = "markitdown[pdf,docx,pptx,xlsx]  (run: bash scripts/install.sh)"

_JSON_MODE = False


def log(msg: str) -> None:
    """Progress lines go to stderr in --json mode so stdout stays pure JSON."""
    stream = sys.stderr if _JSON_MODE else sys.stdout
    print(f"[doc_to_md] {msg}", file=stream, flush=True)


def warn(msg: str) -> None:
    print(f"[doc_to_md] WARNING: {msg}", file=sys.stderr, flush=True)


def die(msg: str, code: int = 2) -> "NoReturn":  # type: ignore[name-defined]
    print(f"[doc_to_md] ERROR: {msg}", file=sys.stderr, flush=True)
    raise SystemExit(code)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def normalize_markdown(text: str) -> str:
    """Clean up converter output: unify newlines, trim trailing space/blank runs."""
    if text is None:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00a0", " ")
    # PDF page-break control characters -> Markdown horizontal rule.
    text = text.replace("\f", "\n\n---\n\n")
    # Collapse 3+ blank lines into one blank line.
    text = re.sub(r"\n{3,}", "\n\n", text)
    lines = [line.rstrip() for line in text.split("\n")]
    text = "\n".join(lines).strip("\n")
    return text + "\n" if text else ""


def truncate_text(text: str, max_chars: Optional[int]) -> Tuple[str, bool, int]:
    """Cut text to max_chars (if set). Returns (text, truncated, omitted_chars)."""
    if not max_chars or max_chars <= 0 or len(text) <= max_chars:
        return text, False, 0
    omitted = len(text) - max_chars
    marker = f"\n\n<!-- truncated: {omitted} characters omitted (--max-chars {max_chars}) -->\n"
    return text[:max_chars].rstrip() + marker, True, omitted


def slugify_anchor(title: str, used: Dict[str, int]) -> str:
    """GitHub-style heading anchor, de-duplicated."""
    slug = title.strip().lower()
    slug = re.sub(r"[^\w\s\-\u4e00-\u9fff]", "", slug)
    slug = re.sub(r"\s+", "-", slug).strip("-") or "document"
    count = used.get(slug, 0)
    used[slug] = count + 1
    return slug if count == 0 else f"{slug}-{count}"


def make_title(rel_path: Path) -> str:
    """Readable heading from a relative file path."""
    stem = rel_path.with_suffix("").as_posix()
    return stem.replace("/", " / ")


def collect_inputs(input_path: Path, recursive: bool) -> List[Path]:
    """Expand a file or directory into a sorted list of supported files."""
    if input_path.is_file():
        return [input_path]
    files: List[Path] = []
    if recursive:
        walker = os.walk(input_path)
        for root, dirs, names in walker:
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for name in sorted(names):
                if name.startswith("."):
                    continue
                p = Path(root) / name
                if p.suffix.lower() in SUPPORTED_EXTENSIONS:
                    files.append(p)
    else:
        for p in sorted(input_path.iterdir()):
            if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in SUPPORTED_EXTENSIONS:
                files.append(p)
    return files


# --------------------------------------------------------------------------- #
# MarkItDown wrapper (API-drift tolerant)
# --------------------------------------------------------------------------- #
def load_markitdown():
    try:
        from markitdown import MarkItDown  # type: ignore
    except Exception as exc:  # pragma: no cover - depends on environment
        die(
            "markitdown is not installed in this Python environment "
            f"({exc}).\nRun: bash scripts/install.sh   (or: pip install '{EXTRAS_HINT}')"
        )
    try:
        return MarkItDown(enable_plugins=False)
    except TypeError:
        return MarkItDown()


def convert_with_markitdown(md: Any, path: Path) -> str:
    """Convert one file with MarkItDown across library versions."""
    result = None
    last_exc: Optional[Exception] = None
    # 1) Preferred modern call: convert(local_path)
    try:
        result = md.convert(str(path))
    except TypeError:
        # Some versions only accept a file-like stream.
        last_exc = None
    except Exception as exc:
        last_exc = exc

    # 2) Fallback: convert_stream(open(path, 'rb'), file_extension=...)
    if result is None:
        try:
            with open(path, "rb") as fh:
                try:
                    result = md.convert_stream(fh, file_extension=path.suffix.lower())
                except TypeError:
                    result = md.convert_stream(fh)
        except Exception as exc:
            raise last_exc or exc

    text = getattr(result, "text_content", None)
    if text is None:
        text = getattr(result, "markdown", None)
    if text is None:
        text = getattr(result, "text", None)
    if text is None:
        text = str(result)
    return normalize_markdown(text)


# --------------------------------------------------------------------------- #
# PDF embedded-image extraction (PyMuPDF)
# --------------------------------------------------------------------------- #
def extract_pdf_images(
    pdf_path: Path,
    out_dir: Path,
    rel_stem: Path,
    min_px: int = 32,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Extract embedded raster images from a PDF into <out>/<rel_stem>_images/.

    Returns (images, error). Each image dict has paths relative to out_dir.
    """
    try:
        try:
            import pymupdf as fitz  # type: ignore  # PyMuPDF >= 1.24.3
        except Exception:
            import fitz  # type: ignore  # older PyMuPDF
    except Exception as exc:
        return [], f"pymupdf not available ({exc}); run bash scripts/install.sh"

    images: List[Dict[str, Any]] = []
    try:
        doc = fitz.open(str(pdf_path))
    except Exception as exc:
        return [], f"could not open PDF for image extraction: {exc}"

    images_dir = out_dir / rel_stem.parent / f"{rel_stem.name}_images"
    seen_xrefs: Dict[int, str] = {}
    try:
        for page_index in range(doc.page_count):
            page = doc.load_page(page_index)
            for img_index, info in enumerate(page.get_images(full=True), start=1):
                xref = int(info[0])
                if xref <= 0:
                    continue
                if xref in seen_xrefs:
                    # Same image reused on multiple pages: record the page reference only once.
                    continue
                try:
                    raw = doc.extract_image(xref)
                except Exception as exc:  # skip individual unreadable image
                    warn(f"{pdf_path}: page {page_index + 1} image xref {xref} failed: {exc}")
                    continue
                if not raw or not raw.get("image"):
                    continue
                width = int(raw.get("width") or 0)
                height = int(raw.get("height") or 0)
                if width < min_px or height < min_px:
                    continue
                ext = str(raw.get("ext") or "png").lower()
                if ext == "jpx":
                    ext = "jp2"
                images_dir.mkdir(parents=True, exist_ok=True)
                filename = f"page{page_index + 1:03d}_img{img_index:02d}.{ext}"
                dest = images_dir / filename
                try:
                    dest.write_bytes(raw["image"])
                except Exception as exc:
                    warn(f"{pdf_path}: could not write extracted image {dest}: {exc}")
                    continue
                seen_xrefs[xref] = filename
                images.append({
                    "page": page_index + 1,
                    "xref": xref,
                    "file": dest.relative_to(out_dir).as_posix(),
                    "width": width,
                    "height": height,
                    "ext": ext,
                    "bytes": dest.stat().st_size,
                })
    finally:
        doc.close()
    return images, None


# --------------------------------------------------------------------------- #
# Main conversion
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=SCRIPT_NAME,
        description=(
            "Batch convert PDF / DOCX / PPTX / XLSX / HTML / CSV / TXT files to "
            "clean Markdown with MarkItDown, write doc_manifest.json, and optionally "
            "merge everything into one Markdown with a table of contents."
        ),
        epilog=(
            "Supported extensions: " + ", ".join(sorted(SUPPORTED_EXTENSIONS)) + "\n"
            "A corrupt file is recorded as an error in doc_manifest.json and the "
            "rest of the batch continues (exit code 0)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("input", help="Input file or directory to convert")
    p.add_argument("-o", "--out", default="doc_md_out",
                   help="Output directory for .md files and doc_manifest.json (default: doc_md_out)")
    p.add_argument("-r", "--recursive", action="store_true",
                   help="Recurse into subdirectories when input is a directory")
    p.add_argument("--combine", action="store_true",
                   help="Also merge all converted documents into combined.md with a TOC")
    p.add_argument("--combine-name", default="combined.md",
                   help="Filename for the merged Markdown (default: combined.md)")
    p.add_argument("--skip-existing", action="store_true",
                   help="Skip files whose .md output already exists")
    p.add_argument("--max-chars", type=int, default=None,
                   help="Truncate each converted document to at most N characters (0 = no limit)")
    p.add_argument("--extract-images", action="store_true",
                   help="Extract embedded images from PDFs into <name>_images/ and list them in the manifest")
    p.add_argument("--min-image-px", type=int, default=32,
                   help="Ignore embedded PDF images smaller than N px on either side (default: 32)")
    p.add_argument("--json", action="store_true",
                   help="Print the manifest summary as JSON on stdout (progress goes to stderr)")
    p.add_argument("--version", action="version", version=f"%(prog)s {SCRIPT_VERSION}")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    global _JSON_MODE
    parser = build_parser()
    args = parser.parse_args(argv)
    _JSON_MODE = bool(args.json)

    started = time.time()
    input_path = Path(args.input).expanduser()
    if not input_path.exists():
        die(f"input path not found: {input_path}")
    out_dir = Path(args.out).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.max_chars is not None and args.max_chars < 0:
        die("--max-chars must be >= 0")

    files = collect_inputs(input_path, args.recursive)
    if not files:
        warn(
            f"no supported files found in {input_path} "
            f"(looked for: {', '.join(sorted(SUPPORTED_EXTENSIONS))})"
            + ("" if args.recursive else "; try --recursive for subfolders")
        )

    md = load_markitdown() if files else None
    base_dir = input_path if input_path.is_dir() else input_path.parent

    items: List[Dict[str, Any]] = []
    combined_parts: List[Tuple[str, str, str]] = []  # (title, anchor, content)
    used_slugs: Dict[str, int] = {}
    out_seen: Dict[str, int] = {}

    for idx, src in enumerate(files, start=1):
        t0 = time.time()
        rel = src.relative_to(base_dir) if input_path.is_dir() else Path(src.name)
        rel_out = rel.with_suffix(".md")
        # Guard against output-name collisions (e.g. a.docx + b.docx never collide,
        # but keep this defensive for odd inputs).
        key = rel_out.as_posix()
        if key in out_seen:
            out_seen[key] += 1
            rel_out = rel_out.with_name(f"{rel_out.stem}_{out_seen[key]}{rel_out.suffix}")
        else:
            out_seen[key] = 1
        dest = out_dir / rel_out
        dest.parent.mkdir(parents=True, exist_ok=True)

        item: Dict[str, Any] = {
            "input": str(src),
            "input_relative": rel.as_posix(),
            "output": rel_out.as_posix(),
            "status": "ok",
            "chars": 0,
            "output_chars": 0,
            "truncated": False,
            "omitted_chars": 0,
            "images": [],
            "error": None,
            "elapsed_ms": 0,
        }

        # ---- convert ------------------------------------------------------ #
        content: Optional[str] = None
        if args.skip_existing and dest.exists():
            item["status"] = "skipped"
            try:
                content = dest.read_text(encoding="utf-8")
                item["chars"] = len(content)
                item["output_chars"] = len(content)
            except Exception as exc:
                warn(f"{src}: existing output unreadable, reconverting ({exc})")
                item["status"] = "ok"
                content = None

        if content is None:
            try:
                content = convert_with_markitdown(md, src)
            except Exception as exc:
                item["status"] = "error"
                item["error"] = f"{type(exc).__name__}: {exc}"
                item["elapsed_ms"] = int((time.time() - t0) * 1000)
                items.append(item)
                warn(f"[{idx}/{len(files)}] {rel} FAILED: {item['error']}")
                continue
            original_len = len(content)
            content, truncated, omitted = truncate_text(content, args.max_chars)
            item["chars"] = original_len
            item["output_chars"] = len(content)
            item["truncated"] = truncated
            item["omitted_chars"] = omitted
            try:
                dest.write_text(content, encoding="utf-8")
            except Exception as exc:
                item["status"] = "error"
                item["error"] = f"write failed: {exc}"
                item["elapsed_ms"] = int((time.time() - t0) * 1000)
                items.append(item)
                warn(f"[{idx}/{len(files)}] {rel} FAILED: {item['error']}")
                continue

        # ---- optional PDF image extraction -------------------------------- #
        if args.extract_images and src.suffix.lower() == ".pdf":
            images, img_error = extract_pdf_images(src, out_dir, rel_out.with_suffix(""), args.min_image_px)
            item["images"] = images
            if img_error:
                item["images_error"] = img_error
                warn(f"{rel}: image extraction problem: {img_error}")
            elif not images:
                item["images_note"] = (
                    "no embedded raster images found; use pdf_to_images.py to render pages"
                )

        item["elapsed_ms"] = int((time.time() - t0) * 1000)
        items.append(item)

        if args.combine:
            title = make_title(rel)
            anchor = slugify_anchor(title, used_slugs)
            combined_parts.append((title, anchor, content))

        log(
            f"[{idx}/{len(files)}] {rel} -> {item['output']} "
            f"({item['output_chars']} chars"
            + (f", {len(item['images'])} images" if item["images"] else "")
            + (", truncated" if item["truncated"] else "")
            + ")"
        )

    # ---- combined markdown ------------------------------------------------ #
    combined_path: Optional[str] = None
    if args.combine:
        combined_file = out_dir / args.combine_name
        ok_parts = [(t, a, c) for (t, a, c) in combined_parts if c is not None]
        lines: List[str] = ["# Combined Documents", ""]
        lines.append(f"_Generated by {GENERATOR} v{SCRIPT_VERSION} · "
                     f"{len(ok_parts)} document(s)_")
        lines.append("")
        lines.append("## Table of Contents")
        lines.append("")
        if ok_parts:
            for n, (title, anchor, _content) in enumerate(ok_parts, start=1):
                lines.append(f"{n}. [{title}](#{anchor})")
        else:
            lines.append("_No documents were converted successfully._")
        lines.append("")
        for n, (title, anchor, content) in enumerate(ok_parts, start=1):
            lines.append("---")
            lines.append("")
            lines.append(f'<a id="{anchor}"></a>')
            lines.append("")
            lines.append(f"## {n}. {title}")
            lines.append("")
            lines.append(content.rstrip("\n"))
            lines.append("")
        try:
            combined_file.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")
            combined_path = args.combine_name
            combined_chars = sum(len(c) for _, _, c in ok_parts)
            log(f"combined {len(ok_parts)} document(s) -> {combined_file} ({combined_chars} chars)")
        except Exception as exc:
            warn(f"could not write combined markdown: {exc}")

    # ---- manifest --------------------------------------------------------- #
    ok_count = sum(1 for i in items if i["status"] == "ok")
    skipped_count = sum(1 for i in items if i["status"] == "skipped")
    error_count = sum(1 for i in items if i["status"] == "error")
    total_images = sum(len(i.get("images", [])) for i in items)
    elapsed = round(time.time() - started, 3)

    manifest: Dict[str, Any] = {
        "generator": GENERATOR,
        "version": SCRIPT_VERSION,
        "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "input": str(input_path.resolve()),
        "out_dir": str(out_dir),
        "options": {
            "recursive": args.recursive,
            "combine": args.combine,
            "combine_name": args.combine_name if args.combine else None,
            "skip_existing": args.skip_existing,
            "max_chars": args.max_chars,
            "extract_images": args.extract_images,
            "min_image_px": args.min_image_px,
        },
        "summary": {
            "total": len(items),
            "ok": ok_count,
            "skipped": skipped_count,
            "errors": error_count,
            "total_chars": sum(i["output_chars"] for i in items),
            "total_images": total_images,
            "elapsed_seconds": elapsed,
        },
        "combined": combined_path,
        "items": items,
    }
    manifest_file = out_dir / "doc_manifest.json"
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if _JSON_MODE:
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
    else:
        log(
            f"done: total={len(items)} ok={ok_count} skipped={skipped_count} "
            f"errors={error_count} images={total_images} in {elapsed}s"
        )
        log(f"manifest: {manifest_file}")
        if combined_path:
            log(f"combined: {out_dir / combined_path}")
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
        print("\n[doc_to_md] interrupted", file=sys.stderr)
        raise SystemExit(130)
