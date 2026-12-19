#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""image_batch.py — batch image cutout / trim / resize / aspect / convert / contact sheet.

Stage 4 of the doc-image-batch skill. Processes one image or a whole folder:

  --cutout      AI background removal with rembg (transparent PNG / WebP)
  --trim        crop transparent or uniform-colour borders ("smart alpha-trim")
  --resize WxH  exact output canvas size
  --max-side N  cap the long side (e.g. 1024)
  --aspect A:B  output aspect ratio: 1:1, 9:16, 16:9, 4:3, ...
                (with --fit contain = pad, cover = center-crop)
  --bg COLOR    composite onto a solid colour (#RRGGBB) or "transparent"
  --format      png | webp | jpg   (plus --quality for jpg/webp)
  --contact-sheet PATH   labelled thumbnail grid of every output
  --prefix / --recursive / --skip-existing / --json

Every run writes `images_manifest.json` into --out.

Examples
--------
    # AI cutout -> alpha-trim -> square transparent PNG -> contact sheet
    python scripts/image_batch.py photos/ --cutout --trim --aspect 1:1 \\
        --format png --contact-sheet out/sheet.png -o out/images

    # Product shots: cutout, fit inside 1024x1024, white background JPG
    python scripts/image_batch.py assets/ --cutout --max-side 1024 --fit contain \\
        --bg "#FFFFFF" --format jpg --quality 90 -o out/products

    # Vertical 9:16 story frame, cover-crop, WebP
    python scripts/image_batch.py hero.jpg --aspect 9:16 --max-side 1920 --fit cover \\
        --format webp --quality 88 -o out/stories

    # Just trim uniform borders from a folder of scans
    python scripts/image_batch.py scans/ --trim --skip-existing -o out/trimmed

    # List rembg model names
    python scripts/image_batch.py --list-models
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_NAME = "image_batch.py"
SCRIPT_VERSION = "1.0.0"
GENERATOR = "doc-image-batch/image_batch.py"

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}

COMMON_MODELS = [
    ("u2net", "general purpose, good default (~170 MB)"),
    ("u2netp", "lighter/faster u2net variant (~4.7 MB)"),
    ("isnet-general-use", "sharp edges, good for products/objects (~170 MB)"),
    ("isnet-anime", "anime/illustration characters (~170 MB)"),
    ("u2net_human_seg", "people / human subjects (~170 MB)"),
    ("silueta", "small general model (~43 MB)"),
    ("birefnet-general", "high quality general model, slower (~900 MB)"),
]

_JSON_MODE = False


def log(msg: str) -> None:
    stream = sys.stderr if _JSON_MODE else sys.stdout
    print(f"[image_batch] {msg}", file=stream, flush=True)


def warn(msg: str) -> None:
    print(f"[image_batch] WARNING: {msg}", file=sys.stderr, flush=True)


def die(msg: str, code: int = 2) -> "NoReturn":  # type: ignore[name-defined]
    print(f"[image_batch] ERROR: {msg}", file=sys.stderr, flush=True)
    raise SystemExit(code)


# --------------------------------------------------------------------------- #
# Lazy imports with friendly errors
# --------------------------------------------------------------------------- #
def import_pillow():
    try:
        from PIL import Image, ImageColor, ImageDraw, ImageFont, ImageOps  # type: ignore
    except Exception as exc:  # pragma: no cover
        die(f"Pillow is not installed in this Python environment ({exc}). Run: bash scripts/install.sh")
    return Image, ImageOps, ImageDraw, ImageFont, ImageColor


def make_rembg_session(model: str):
    try:
        from rembg import new_session  # type: ignore
    except Exception as exc:  # pragma: no cover
        die(
            "rembg is not installed in this Python environment "
            f"({exc}). Run: bash scripts/install.sh   (or: pip install 'rembg[cpu]')"
        )
    try:
        return new_session(model)
    except Exception as exc:
        die(
            f"could not create rembg session for model '{model}': {exc}\n"
            "First use downloads weights to ~/.u2net (check your network). "
            "Try a smaller model such as --model u2netp or --model silueta."
        )


def rembg_remove(img, session, args):
    from rembg import remove  # type: ignore
    kwargs: Dict[str, Any] = {
        "session": session,
        "post_process_mask": bool(args.post_process_mask),
    }
    if args.alpha_matting:
        kwargs.update({
            "alpha_matting": True,
            "alpha_matting_foreground_threshold": args.alpha_matting_fg,
            "alpha_matting_background_threshold": args.alpha_matting_bg,
            "alpha_matting_erode_size": args.alpha_matting_erode,
        })
    try:
        return remove(img, **kwargs)
    except MemoryError as exc:
        if args.alpha_matting:
            raise RuntimeError(
                "--alpha-matting ran out of memory (pymatting needs ~2 GB+ free RAM); "
                "re-run without --alpha-matting, or use --model u2netp/silueta for smaller masks"
            ) from exc
        raise


# --------------------------------------------------------------------------- #
# Small parsers
# --------------------------------------------------------------------------- #
def parse_size(spec: str) -> Tuple[int, int]:
    text = spec.strip().lower().replace("×", "x").replace("*", "x")
    if "x" not in text:
        raise ValueError(f"expected WxH such as 1024x1024, got '{spec}'")
    w_s, h_s = text.split("x", 1)
    try:
        w, h = int(w_s), int(h_s)
    except ValueError:
        raise ValueError(f"expected WxH such as 1024x1024, got '{spec}'")
    if w <= 0 or h <= 0:
        raise ValueError(f"width and height must be positive, got '{spec}'")
    if w > 20000 or h > 20000:
        raise ValueError(f"size too large (max 20000 per side), got '{spec}'")
    return w, h


def parse_aspect(spec: str) -> float:
    text = spec.strip().lower().replace("：", ":").replace("/", ":").replace("x", ":")
    if ":" not in text:
        raise ValueError(f"expected W:H such as 16:9, got '{spec}'")
    a, b = text.split(":", 1)
    try:
        aw, ah = float(a), float(b)
    except ValueError:
        raise ValueError(f"expected W:H such as 16:9, got '{spec}'")
    if aw <= 0 or ah <= 0:
        raise ValueError(f"aspect sides must be positive, got '{spec}'")
    ratio = aw / ah
    if not (0.05 <= ratio <= 20):
        raise ValueError(f"aspect ratio out of range (0.05..20), got '{spec}'")
    return ratio


def parse_color(spec: str, ImageColor) -> Tuple[int, int, int, int]:
    """Parse '#RRGGBB', '#RGB', '#RRGGBBAA', 'r,g,b' or a CSS colour name."""
    s = spec.strip()
    if s.startswith("#") and len(s) == 9:  # #RRGGBBAA
        try:
            r = int(s[1:3], 16); g = int(s[3:5], 16); b = int(s[5:7], 16); a = int(s[7:9], 16)
            return (r, g, b, a)
        except ValueError:
            raise ValueError(f"invalid colour: '{spec}'")
    try:
        if "," in s:
            parts = [int(p.strip()) for p in s.split(",")]
            if len(parts) == 3:
                parts.append(255)
            if len(parts) != 4 or any(not (0 <= v <= 255) for v in parts):
                raise ValueError
            return tuple(parts)  # type: ignore[return-value]
        rgb = ImageColor.getrgb(s)
        if len(rgb) == 4:
            return rgb  # type: ignore[return-value]
        return (rgb[0], rgb[1], rgb[2], 255)
    except Exception:
        raise ValueError(f"invalid colour: '{spec}' (use #RRGGBB, a CSS name like white, or transparent)")


def is_transparent_spec(spec: Optional[str]) -> bool:
    if spec is None:
        return True
    return spec.strip().lower() in ("transparent", "none", "alpha", "auto", "")


# --------------------------------------------------------------------------- #
# Image operations
# --------------------------------------------------------------------------- #
def trim_image(img, mode: str, tolerance: int, alpha_threshold: int, pad: int):
    """Crop transparent / uniform-colour borders. Returns (image, info dict)."""
    w, h = img.size
    info: Dict[str, Any] = {"applied": False, "mode": mode, "bbox": None}
    if mode == "auto":
        alpha = img.getchannel("A")
        lo, _hi = alpha.getextrema()
        mode = "alpha" if lo < 250 else "uniform"
        info["mode"] = mode

    bbox = None
    if mode == "alpha":
        alpha = img.getchannel("A")
        mask = alpha.point(lambda a: 255 if a > alpha_threshold else 0)
        bbox = mask.getbbox()
    else:  # uniform
        try:
            import numpy as np  # type: ignore
        except Exception as exc:
            raise RuntimeError(f"numpy is required for uniform trim ({exc})")
        rgb = img.convert("RGB")
        arr = np.asarray(rgb, dtype=np.int16)
        top = arr[0, :, :]
        bottom = arr[-1, :, :]
        left = arr[:, 0, :]
        right = arr[:, -1, :]
        border = np.concatenate([top, bottom, left, right], axis=0)
        bg = np.median(border, axis=0)
        diff = np.abs(arr - bg).max(axis=2) > tolerance
        ys, xs = np.where(diff)
        if xs.size:
            bbox = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)

    if bbox is None:
        info["note"] = "nothing to trim"
        return img, info

    x0, y0, x1, y1 = bbox
    if pad:
        x0 = max(0, x0 - pad); y0 = max(0, y0 - pad)
        x1 = min(w, x1 + pad); y1 = min(h, y1 + pad)
    info["bbox"] = [x0, y0, x1, y1]
    if (x0, y0, x1, y1) == (0, 0, w, h):
        info["note"] = "already tight"
        return img, info
    info["applied"] = True
    return img.crop((x0, y0, x1, y1)), info


def compute_canvas(w: int, h: int, aspect: Optional[float], resize: Optional[Tuple[int, int]],
                   max_side: Optional[int], allow_upscale: bool) -> Tuple[int, int]:
    """Decide the target canvas size from --resize / --aspect / --max-side."""
    if resize is not None:
        return resize
    if aspect is None and max_side is None:
        return (w, h)
    long_src = max(w, h)
    if max_side is None:
        long_out = long_src
    elif allow_upscale or max_side < long_src:
        long_out = max_side
    else:
        long_out = long_src
    if aspect is None:
        scale = long_out / long_src
        return (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
    if aspect >= 1.0:
        cw = long_out
        ch = max(1, int(round(long_out / aspect)))
    else:
        ch = long_out
        cw = max(1, int(round(long_out * aspect)))
    return (cw, ch)


def fit_to_canvas(img, cw: int, ch: int, fit: str, fill_rgba: Tuple[int, int, int, int], Image):
    """Scale + place img on a cw x ch RGBA canvas using contain (pad) or cover (crop)."""
    w, h = img.size
    if (w, h) == (cw, ch):
        return img
    LANCZOS = getattr(Image, "Resampling", Image).LANCZOS
    if fit == "cover":
        scale = max(cw / w, ch / h)
        nw = max(cw, int(round(w * scale)))
        nh = max(ch, int(round(h * scale)))
        resized = img.resize((nw, nh), LANCZOS) if (nw, nh) != (w, h) else img
        left = (nw - cw) // 2
        top = (nh - ch) // 2
        return resized.crop((left, top, left + cw, top + ch))
    # contain
    scale = min(cw / w, ch / h)
    nw = max(1, min(cw, int(round(w * scale))))
    nh = max(1, min(ch, int(round(h * scale))))
    resized = img.resize((nw, nh), LANCZOS) if (nw, nh) != (w, h) else img
    canvas = Image.new("RGBA", (cw, ch), fill_rgba)
    ox = (cw - nw) // 2
    oy = (ch - nh) // 2
    canvas.alpha_composite(resized, (ox, oy))
    return canvas


def resolve_format(fmt: Optional[str], src_suffix: str, cutout: bool) -> str:
    if fmt:
        return "jpg" if fmt == "jpeg" else fmt
    if cutout:
        return "png"
    ext = src_suffix.lower().lstrip(".")
    if ext == "jpeg":
        return "jpg"
    if ext in ("png", "webp", "jpg"):
        return ext
    return "png"


def save_image(img, dest: Path, fmt: str, quality: int, Image) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "jpg":
        if img.mode != "RGB":
            img = img.convert("RGB")
        img.save(str(dest), format="JPEG", quality=quality, optimize=True, progressive=True)
    elif fmt == "webp":
        img.save(str(dest), format="WEBP", quality=quality, method=4)
    else:
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
        img.save(str(dest), format="PNG", optimize=True)


# --------------------------------------------------------------------------- #
# Contact sheet
# --------------------------------------------------------------------------- #
def find_font_path() -> Optional[str]:
    candidates = [
        # Linux
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        # macOS
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        # Windows
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return None


def load_font(size: int, ImageFont):
    path = find_font_path()
    if path:
        try:
            return ImageFont.truetype(path, size), True
        except Exception:
            pass
    try:
        return ImageFont.load_default(size=size), False
    except TypeError:  # older Pillow
        return ImageFont.load_default(), False


def make_checkerboard(w: int, h: int, cell: int, c1, c2, Image, ImageDraw):
    board = Image.new("RGB", (w, h), c1)
    draw = ImageDraw.Draw(board)
    for y in range(0, h, cell):
        for x in range(0, w, cell):
            if ((x // cell) + (y // cell)) % 2 == 1:
                draw.rectangle([x, y, min(x + cell - 1, w - 1), min(y + cell - 1, h - 1)], fill=c2)
    return board


def make_contact_sheet(entries: List[Tuple[str, Path, str]], dest: Path, cols: Optional[int],
                       thumb: int, Image, ImageDraw, ImageFont) -> Dict[str, Any]:
    """entries: [(label, image_path, kind)]; kind in {'alpha','opaque','error'}."""
    n = len(entries)
    if n == 0:
        raise ValueError("no images for contact sheet")
    cols = cols or min(4, max(1, int(math.ceil(math.sqrt(n)))))
    cols = max(1, min(cols, n))
    rows = int(math.ceil(n / cols))
    margin = 16
    gap = 12
    label_h = 30
    cell_w = thumb
    cell_h = thumb
    sheet_w = margin * 2 + cols * cell_w + (cols - 1) * gap
    sheet_h = margin * 2 + rows * (cell_h + label_h) + (rows - 1) * gap

    sheet = Image.new("RGB", (sheet_w, sheet_h), (24, 26, 30))
    draw = ImageDraw.Draw(sheet)
    font, cjk_ok = load_font(14, ImageFont)
    LANCZOS = getattr(Image, "Resampling", Image).LANCZOS
    checker = make_checkerboard(cell_w, cell_h, 10, (58, 62, 70), (44, 48, 55), Image, ImageDraw)
    inner = 8

    for i, (label, path, kind) in enumerate(entries):
        r, c = divmod(i, cols)
        x = margin + c * (cell_w + gap)
        y = margin + r * (cell_h + label_h + gap)

        # Cell background
        if kind == "alpha":
            sheet.paste(checker, (x, y))
        else:
            draw.rectangle([x, y, x + cell_w - 1, y + cell_h - 1], fill=(38, 41, 47))

        if kind != "error" and path.exists():
            try:
                ink = Image.open(path)
                ink.load()
                if ink.mode not in ("RGB", "RGBA"):
                    ink = ink.convert("RGBA")
                box_w, box_h = cell_w - inner * 2, cell_h - inner * 2
                ink.thumbnail((box_w, box_h), LANCZOS)
                ox = x + (cell_w - ink.width) // 2
                oy = y + (cell_h - ink.height) // 2
                if ink.mode == "RGBA":
                    layer = sheet.convert("RGBA")
                    layer.alpha_composite(ink, (ox, oy))
                    sheet = layer.convert("RGB")
                else:
                    sheet.paste(ink, (ox, oy))
            except Exception as exc:
                warn(f"contact sheet: could not open {path}: {exc}")
                kind = "error"

        draw = ImageDraw.Draw(sheet)
        if kind == "error":
            draw.text((x + 10, y + cell_h // 2 - 8), "FAILED", fill=(255, 110, 110), font=font)
        else:
            text = label if (cjk_ok or label.isascii()) else label.encode("ascii", "replace").decode("ascii")
            max_w = cell_w - 6
            while text and draw.textlength(text, font=font) > max_w:
                text = text[:-2] + "…" if len(text) > 2 else text[:-1]
            draw.text((x + 3, y + cell_h + 6), text, fill=(228, 232, 238), font=font)

        draw.rectangle([x, y, x + cell_w - 1, y + cell_h - 1], outline=(70, 75, 85))

    dest.parent.mkdir(parents=True, exist_ok=True)
    ext = dest.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        sheet.save(str(dest), format="JPEG", quality=90, optimize=True)
    elif ext == ".webp":
        sheet.save(str(dest), format="WEBP", quality=90, method=4)
    else:
        sheet.save(str(dest), format="PNG", optimize=True)
    return {"path": str(dest), "width": sheet_w, "height": sheet_h, "columns": cols,
            "rows": rows, "cells": n, "thumb": thumb, "bytes": dest.stat().st_size}


# --------------------------------------------------------------------------- #
# Input collection
# --------------------------------------------------------------------------- #
def collect_images(inputs: List[str], recursive: bool) -> List[Tuple[Path, Path]]:
    """Returns list of (source_path, relative_path_used_for_output)."""
    results: List[Tuple[Path, Path]] = []
    for raw in inputs:
        p = Path(raw).expanduser()
        if not p.exists():
            die(f"input not found: {p}")
        if p.is_file():
            if p.suffix.lower() not in IMAGE_EXTENSIONS:
                warn(f"{p} is not a supported image ({', '.join(sorted(IMAGE_EXTENSIONS))}), skipped")
                continue
            results.append((p, Path(p.name)))
        elif p.is_dir():
            if recursive:
                for root, dirs, names in os.walk(p):
                    dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                    for name in sorted(names):
                        if name.startswith("."):
                            continue
                        fp = Path(root) / name
                        if fp.suffix.lower() in IMAGE_EXTENSIONS:
                            results.append((fp, fp.relative_to(p)))
            else:
                for fp in sorted(p.iterdir()):
                    if fp.is_file() and not fp.name.startswith(".") and fp.suffix.lower() in IMAGE_EXTENSIONS:
                        results.append((fp, Path(fp.name)))
        else:
            warn(f"{p} is neither a file nor a directory, skipped")
    return results


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    epilog = "rembg models:\n" + "\n".join(
        f"  {name:<18} {desc}" for name, desc in COMMON_MODELS
    ) + (
        "\n\nProcessing order per image: cutout -> trim -> canvas (aspect/resize/max-side, "
        "contain or cover) -> background (composite/flatten) -> save -> contact sheet."
    )
    p = argparse.ArgumentParser(
        prog=SCRIPT_NAME,
        description=(
            "Batch process images: AI background removal (rembg), transparent/uniform border trim, "
            "resize / aspect-ratio canvas with contain or cover, background compositing, "
            "format conversion, and a labelled contact sheet. Writes images_manifest.json."
        ),
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("inputs", nargs="*", help="Image files and/or folders to process")
    p.add_argument("-o", "--out", default="image_out",
                   help="Output directory for processed images + images_manifest.json (default: image_out)")
    p.add_argument("-r", "--recursive", action="store_true",
                   help="Recurse into subfolders when an input is a directory")

    # Cutout
    p.add_argument("--cutout", action="store_true",
                   help="Remove background with rembg (AI cutout; outputs RGBA PNG by default)")
    p.add_argument("--model", default="u2net",
                   help="rembg model name (default: u2net; see --list-models)")
    p.add_argument("--alpha-matting", action="store_true",
                   help="Finer hair/edge alpha matting (slower; needs pymatting from rembg[cpu])")
    p.add_argument("--alpha-matting-fg", type=int, default=240, help="Alpha matting foreground threshold (default 240)")
    p.add_argument("--alpha-matting-bg", type=int, default=10, help="Alpha matting background threshold (default 10)")
    p.add_argument("--alpha-matting-erode", type=int, default=10, help="Alpha matting erosion size (default 10)")
    p.add_argument("--post-process-mask", action="store_true",
                   help="Clean up small holes/noise in the rembg mask")
    p.add_argument("--list-models", action="store_true", help="List common rembg models and exit")

    # Trim
    p.add_argument("--trim", action="store_true",
                   help="Crop transparent (alpha) or uniform-colour borders")
    p.add_argument("--trim-mode", choices=["auto", "alpha", "uniform"], default="auto",
                   help="Border detection: auto (alpha if transparent, else uniform), alpha, uniform (default auto)")
    p.add_argument("--trim-tolerance", type=int, default=12,
                   help="Uniform-border colour tolerance 0-255 per channel (default 12)")
    p.add_argument("--trim-alpha-threshold", type=int, default=8,
                   help="Alpha value above which a pixel counts as content (default 8)")
    p.add_argument("--trim-pad", type=int, default=0,
                   help="Keep N pixels of border around the trimmed content (default 0)")

    # Size / aspect
    p.add_argument("--resize", metavar="WxH", default=None,
                   help="Exact output canvas, e.g. 1080x1080 or 1080x1920")
    p.add_argument("--max-side", type=int, default=None,
                   help="Cap the long side to N pixels (e.g. 1024); without --aspect keeps ratio")
    p.add_argument("--aspect", default=None,
                   help="Target aspect ratio: 1:1, 9:16, 16:9, 4:3, ...")
    p.add_argument("--fit", choices=["contain", "cover"], default="contain",
                   help="contain = fit inside & pad; cover = fill & center-crop (default contain)")
    p.add_argument("--allow-upscale", action="store_true",
                   help="Allow scaling up beyond the source size with --max-side")

    # Output look
    p.add_argument("--bg", default=None,
                   help="Background: '#RRGGBB' (or CSS name) to composite over, or 'transparent' to keep alpha. "
                        "Default: transparent for png/webp, white for jpg")
    p.add_argument("--format", choices=["png", "webp", "jpg", "jpeg"], default=None,
                   help="Output format (default: png when --cutout, otherwise keep input format)")
    p.add_argument("--quality", type=int, default=90,
                   help="Quality 1-100 for jpg/webp output (default 90)")
    p.add_argument("--prefix", default="",
                   help="Prefix added to every output filename (default none)")
    p.add_argument("--skip-existing", action="store_true",
                   help="Skip images whose output file already exists")

    # Contact sheet
    p.add_argument("--contact-sheet", metavar="PATH", default=None,
                   help="Write a labelled thumbnail grid of all outputs to PATH (.png/.jpg/.webp)")
    p.add_argument("--contact-cols", type=int, default=None,
                   help="Columns in the contact sheet (default: auto, up to 4)")
    p.add_argument("--thumb-size", type=int, default=320,
                   help="Contact sheet cell size in pixels (default 320)")

    p.add_argument("--json", action="store_true",
                   help="Print the manifest as JSON on stdout (progress goes to stderr)")
    p.add_argument("--version", action="version", version=f"%(prog)s {SCRIPT_VERSION}")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    global _JSON_MODE
    parser = build_parser()
    args = parser.parse_args(argv)
    _JSON_MODE = bool(args.json)

    if args.list_models:
        print("Common rembg models (any rembg model name also works):")
        for name, desc in COMMON_MODELS:
            print(f"  {name:<18} {desc}")
        print("\nWeights are downloaded to ~/.u2net (or $U2NET_HOME) on first use.")
        return 0

    if not args.inputs:
        parser.error("no inputs given (provide at least one image file or folder)")

    if not (1 <= args.quality <= 100):
        die("--quality must be between 1 and 100")
    if args.max_side is not None and args.max_side < 8:
        die("--max-side must be >= 8")
    if args.thumb_size < 64:
        die("--thumb-size must be >= 64")

    Image, ImageOps, ImageDraw, ImageFont, ImageColor = import_pillow()

    resize_wh: Optional[Tuple[int, int]] = None
    aspect_ratio: Optional[float] = None
    try:
        if args.resize:
            resize_wh = parse_size(args.resize)
        if args.aspect:
            aspect_ratio = parse_aspect(args.aspect)
    except ValueError as exc:
        die(str(exc))

    if resize_wh is not None and aspect_ratio is not None:
        if abs((resize_wh[0] / resize_wh[1]) - aspect_ratio) > 0.02 * aspect_ratio:
            warn(f"--resize {resize_wh[0]}x{resize_wh[1]} and --aspect {args.aspect} disagree; "
                 f"--resize wins, --aspect is ignored")

    # Background interpretation
    bg_transparent_req = is_transparent_spec(args.bg)
    bg_rgba: Tuple[int, int, int, int] = (0, 0, 0, 0)
    if not bg_transparent_req:
        try:
            bg_rgba = parse_color(args.bg, ImageColor)  # type: ignore[arg-type]
        except ValueError as exc:
            die(str(exc))

    inputs = collect_images(args.inputs, args.recursive)
    if not inputs:
        warn("no supported images found")
    out_dir = Path(args.out).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    # rembg session is created once and reused for every image.
    session = make_rembg_session(args.model) if args.cutout and inputs else None
    if args.cutout and inputs:
        log(f"rembg model: {args.model}"
            + (" (alpha matting)" if args.alpha_matting else "")
            + " — first use downloads weights to ~/.u2net")

    started = time.time()
    items: List[Dict[str, Any]] = []
    sheet_entries: List[Tuple[str, Path, str]] = []
    used_outputs: Dict[str, int] = {}
    jpg_flatten_warned = False

    for idx, (src, rel) in enumerate(inputs, start=1):
        t0 = time.time()
        fmt = resolve_format(args.format, src.suffix, args.cutout)
        rel_out = rel.parent / f"{args.prefix}{rel.stem}.{fmt}"
        key = rel_out.as_posix().lower()
        if key in used_outputs:
            used_outputs[key] += 1
            rel_out = rel_out.with_name(f"{rel_out.stem}_{used_outputs[key]}{rel_out.suffix}")
            key = rel_out.as_posix().lower()
        used_outputs.setdefault(key, 1)
        dest = out_dir / rel_out

        item: Dict[str, Any] = {
            "input": str(src),
            "input_relative": rel.as_posix(),
            "output": rel_out.as_posix(),
            "status": "ok",
            "format": fmt,
            "operations": [],
            "source": None,
            "result": None,
            "cutout": None,
            "trim": None,
            "canvas": None,
            "background": None,
            "error": None,
            "elapsed_ms": 0,
        }
        if args.cutout:
            item["operations"].append("cutout")
        if args.trim:
            item["operations"].append("trim")
        if resize_wh or aspect_ratio or args.max_side:
            item["operations"].append("resize")
        if not bg_transparent_req:
            item["operations"].append("bg")
        item["operations"].append(f"convert:{fmt}")

        if args.skip_existing and dest.exists():
            item["status"] = "skipped"
            item["elapsed_ms"] = int((time.time() - t0) * 1000)
            try:
                with Image.open(dest) as existing:
                    item["result"] = {
                        "width": existing.width, "height": existing.height,
                        "mode": existing.mode,
                        "has_alpha": ("A" in existing.getbands()) or ("transparency" in existing.info),
                        "bytes": dest.stat().st_size,
                    }
                kind = "alpha" if item["result"]["has_alpha"] else "opaque"
            except Exception:
                kind = "opaque"
            items.append(item)
            sheet_entries.append((f"#{idx} {rel.name}", dest, kind))
            log(f"[{idx}/{len(inputs)}] {rel} SKIPPED (exists): {item['output']}")
            continue

        try:
            with Image.open(src) as opened:
                opened.load()
                img = ImageOps.exif_transpose(opened)
                src_size = img.size
                item["source"] = {"width": src_size[0], "height": src_size[1], "mode": img.mode}
                img = img.convert("RGBA")

            # 1) AI background removal
            if args.cutout:
                img = rembg_remove(img, session, args)
                if not isinstance(img, Image.Image):
                    raise RuntimeError("rembg did not return an image")
                img = img.convert("RGBA")
                item["cutout"] = {"model": args.model, "alpha_matting": bool(args.alpha_matting)}

            # 2) Trim borders
            if args.trim:
                img, trim_info = trim_image(
                    img, args.trim_mode, args.trim_tolerance,
                    args.trim_alpha_threshold, args.trim_pad,
                )
                item["trim"] = trim_info

            # 3) Canvas (aspect / resize / max-side)
            tw, th = compute_canvas(img.size[0], img.size[1], aspect_ratio, resize_wh,
                                    args.max_side, args.allow_upscale)
            # Is the final output opaque? (solid --bg, or jpg which has no alpha)
            flatten = (not bg_transparent_req) or fmt == "jpg"
            fill_rgba = bg_rgba if not bg_transparent_req else (0, 0, 0, 0)
            if bg_transparent_req and fmt == "jpg":
                fill_rgba = (255, 255, 255, 255)
                if not jpg_flatten_warned and img.getchannel("A").getextrema()[0] < 250:
                    warn("jpg has no alpha channel — transparent areas are flattened onto white "
                         "(use --format png or webp to keep transparency)")
                    jpg_flatten_warned = True
            img = fit_to_canvas(img, tw, th, args.fit, fill_rgba, Image)
            item["canvas"] = {"width": tw, "height": th, "fit": args.fit,
                              "aspect": args.aspect, "resize": args.resize, "max_side": args.max_side}

            # 4) Background composite / flatten
            if flatten:
                if bg_transparent_req and fmt == "jpg":
                    flat = (255, 255, 255)
                else:
                    flat = (bg_rgba[0], bg_rgba[1], bg_rgba[2])
                base = Image.new("RGBA", img.size, flat + (255,))
                base.alpha_composite(img)
                img = base.convert("RGB")
                item["background"] = {"mode": "solid", "color": "#%02X%02X%02X" % flat}
            else:
                item["background"] = {"mode": "transparent", "color": None}

            # 5) Save
            save_image(img, dest, fmt, args.quality, Image)
            has_alpha = img.mode == "RGBA"
            item["result"] = {
                "width": img.width,
                "height": img.height,
                "mode": img.mode,
                "has_alpha": has_alpha,
                "bytes": dest.stat().st_size,
            }
            item["elapsed_ms"] = int((time.time() - t0) * 1000)
            items.append(item)
            sheet_entries.append((f"#{idx} {rel.name}", dest,
                                  "alpha" if has_alpha else "opaque"))
            log(f"[{idx}/{len(inputs)}] {rel} -> {item['output']} "
                f"{img.width}x{img.height} {img.mode} "
                f"({', '.join(item['operations'])}, {item['elapsed_ms']} ms)")
        except Exception as exc:
            item["status"] = "error"
            item["error"] = f"{type(exc).__name__}: {exc}"
            item["elapsed_ms"] = int((time.time() - t0) * 1000)
            items.append(item)
            sheet_entries.append((f"#{idx} {rel.name}", dest, "error"))
            warn(f"[{idx}/{len(inputs)}] {rel} FAILED: {item['error']}")

    # 6) Contact sheet
    contact_info: Optional[Dict[str, Any]] = None
    contact_rel: Optional[str] = None
    if args.contact_sheet:
        sheet_path = Path(args.contact_sheet).expanduser()
        if not sheet_path.is_absolute():
            sheet_path = (Path.cwd() / sheet_path).resolve()
        if sheet_entries:
            try:
                contact_info = make_contact_sheet(
                    sheet_entries, sheet_path, args.contact_cols, args.thumb_size,
                    Image, ImageDraw, ImageFont,
                )
                try:
                    contact_rel = sheet_path.relative_to(out_dir).as_posix()
                except ValueError:
                    contact_rel = str(sheet_path)
                log(f"contact sheet: {sheet_path} ({contact_info['columns']}x{contact_info['rows']} cells, "
                    f"{contact_info['width']}x{contact_info['height']})")
            except Exception as exc:
                warn(f"contact sheet failed: {exc}")
        else:
            warn("contact sheet skipped: no images were processed")

    ok_count = sum(1 for i in items if i["status"] == "ok")
    skipped_count = sum(1 for i in items if i["status"] == "skipped")
    error_count = sum(1 for i in items if i["status"] == "error")
    elapsed = round(time.time() - started, 3)

    manifest: Dict[str, Any] = {
        "generator": GENERATOR,
        "version": SCRIPT_VERSION,
        "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "input": [str(Path(i).expanduser()) for i in args.inputs],
        "out_dir": str(out_dir),
        "options": {
            "cutout": args.cutout,
            "model": args.model if args.cutout else None,
            "alpha_matting": bool(args.alpha_matting) if args.cutout else False,
            "post_process_mask": bool(args.post_process_mask),
            "trim": args.trim,
            "trim_mode": args.trim_mode if args.trim else None,
            "trim_tolerance": args.trim_tolerance,
            "trim_alpha_threshold": args.trim_alpha_threshold,
            "trim_pad": args.trim_pad,
            "resize": args.resize,
            "max_side": args.max_side,
            "aspect": args.aspect,
            "fit": args.fit,
            "allow_upscale": args.allow_upscale,
            "bg": args.bg,
            "format": args.format,
            "quality": args.quality,
            "prefix": args.prefix,
            "recursive": args.recursive,
            "skip_existing": args.skip_existing,
            "contact_sheet": args.contact_sheet,
            "contact_cols": args.contact_cols,
            "thumb_size": args.thumb_size,
        },
        "summary": {
            "total": len(items),
            "ok": ok_count,
            "skipped": skipped_count,
            "errors": error_count,
            "elapsed_seconds": elapsed,
        },
        "contact_sheet": contact_info,
        "contact_sheet_path": contact_rel,
        "items": items,
    }
    manifest_file = out_dir / "images_manifest.json"
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if _JSON_MODE:
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
    else:
        log(f"done: total={len(items)} ok={ok_count} skipped={skipped_count} "
            f"errors={error_count} in {elapsed}s")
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
        print("\n[image_batch] interrupted", file=sys.stderr)
        raise SystemExit(130)
