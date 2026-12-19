---
name: doc-image-batch
description: Batch-process documents and images locally — convert PDF, Word, PowerPoint, Excel, HTML, CSV and text files to clean Markdown with MarkItDown (optionally merging them into one TOC-marked file and extracting embedded PDF images), render PDF pages to PNG/JPG with PyMuPDF, and batch-process images with rembg + Pillow (AI background removal, alpha/uniform border trim, resize, aspect-ratio contain/cover, solid background, format conversion, labelled contact sheet). Use when the user wants to convert or extract text from a batch of documents, turn PDF pages into images, remove backgrounds or crop/resize a folder of images, or build a document/image preprocessing pipeline.
---

# Doc Image Batch

A five-stage local pipeline for document and image batch work:
**intake & triage → documents to Markdown → PDF pages to images → batch image
cutout / trim / resize / contact sheet → QA & troubleshooting**.
Every stage has a script in `scripts/` and a concrete pass/fail check, so an
Agent can run the whole pipeline unattended on a folder and hand back verified
files plus manifests.

Relative paths in every command below are relative to the skill folder (the
folder containing this `SKILL.md`). If you installed with
`bash scripts/install.sh`, run scripts with `.venv/bin/python` (or activate
`.venv` first: `source .venv/bin/activate`).

**Non-negotiable rules:**

- Everything runs **locally**. Never upload the user's documents or images to
  an online converter, OCR site or cutout service. The only network access is
  the one-time download of the Python packages (install) and the optional
  rembg model weights (`~/.u2net`).
- Never write outputs over the user's source files. Every script writes into
  its own `--out` directory; keep it that way.
- Report errors honestly. If a file failed conversion (corrupt, encrypted,
  unsupported), say which one and why — do not claim the batch is complete
  without checking the manifest.

---

## 0. Prerequisites and quick check

```bash
bash scripts/install.sh          # creates ./.venv with markitdown[pdf,docx,pptx,xlsx], pymupdf, rembg[cpu,cli], Pillow
source .venv/bin/activate        # optional: or call .venv/bin/python directly
python scripts/doc_to_md.py --help
python scripts/pdf_to_images.py --help
python scripts/image_batch.py --help
python scripts/image_batch.py --list-models
```

Requirements handled by `install.sh`: **Python 3.9+** and the packages in
`scripts/requirements.txt` (`markitdown[pdf,docx,pptx,xlsx]`, `pymupdf`,
`rembg[cpu,cli]`, `Pillow`). There is **no** ffmpeg / LibreOffice / system
binary dependency, and no 2 GB+ PyTorch/Docling install.

| File | Role |
|------|------|
| `scripts/doc_to_md.py` | Stage 2: batch documents → Markdown, `--combine`, `--extract-images`, `doc_manifest.json` |
| `scripts/pdf_to_images.py` | Stage 3: PDF pages → PNG/JPG/WebP, `pages_manifest.json` |
| `scripts/image_batch.py` | Stage 4: cutout / trim / resize / aspect / bg / format / contact sheet, `images_manifest.json` |
| `scripts/install.sh` | Creates `.venv`, installs requirements, verifies imports |
| `examples/workflow.example.md` | Full example session on a mixed folder |
| `examples/manifest.example.json` | Real structure of all three manifests |
| `examples/sample.csv`, `examples/sample.html` | Tiny fixtures for a quick smoke test |

Notes that save time later:

- `doc_to_md.py` uses Microsoft **MarkItDown** (MIT). Supported extensions:
  `.pdf .docx .pptx .xlsx .html .htm .csv .txt`.
- `pdf_to_images.py` uses **PyMuPDF** (`pymupdf`, imported as `fitz` fallback).
- `image_batch.py --cutout` uses **rembg**. First use of a model downloads
  weights into `~/.u2net` (override with `$U2NET_HOME`): `u2net` ≈ 168 MB,
  `u2netp` ≈ 4.7 MB, `silueta` ≈ 43 MB.
- `--alpha-matting` uses pymatting and needs ~2 GB+ free RAM; on small machines
  omit it or use a smaller model.

---

## Stage 1 — Intake & format triage

**Goal:** know exactly what the user handed you before running anything, and
route every file to the right script/output directory.

### 1a. Inventory the input

```bash
# What is in the folder? (counts by extension + total size)
python - <<'PY'
import os, collections
root = "inbox"   # <- the user's folder or file
counts = collections.Counter(); sizes = collections.Counter()
for base, dirs, files in os.walk(root):
    for f in files:
        ext = os.path.splitext(f)[1].lower() or "(none)"
        p = os.path.join(base, f); counts[ext] += 1; sizes[ext] += os.path.getsize(p)
for ext, n in counts.most_common():
    print(f"{ext:8} {n:4} files  {sizes[ext]/1e6:8.2f} MB")
PY
```

### 1b. Route by type

| Input type | Extensions | Route | Output dir to suggest |
|------------|------------|-------|------------------------|
| Text documents | `.pdf .docx .pptx .xlsx .html .htm .csv .txt` | `doc_to_md.py` | `out/md/` |
| PDF that needs visual layout / figures / thumbnails / OCR prep | `.pdf` | `pdf_to_images.py` (in addition to `doc_to_md.py` when text is also wanted) | `out/pages/` |
| Raster images to cut out, crop, resize or convert | `.png .jpg .jpeg .webp .bmp .tif .tiff` | `image_batch.py` | `out/images/` |

Decisions to make now (state them briefly to the user if not obvious):

- **Text vs. visuals for PDFs**: run `doc_to_md.py` for text; add
  `--extract-images` to pull embedded raster images; run `pdf_to_images.py`
  when the user needs page images (slides, scanned pages, charts, previews).
- **Scanned PDFs**: `doc_to_md.py` returns little or no text. Detect this by
  checking the converted `.md` length; then render pages with
  `pdf_to_images.py` so the pages can be read visually (or handed to an OCR/vision step).
- **Output directory**: default is `<cwd>/doc_md_out`, `pages_out`, `image_out`.
  Pick one clean root such as `out/md`, `out/pages`, `out/images` so the user
  can find everything.
- **Existing outputs**: pass `--skip-existing` for re-runs to keep prior work.

### 1c. Optional smoke test

```bash
python scripts/doc_to_md.py examples/sample.csv --out /tmp/dib_smoke --json | tail -20
```

**Checklist before Stage 2:**

- [ ] File counts by extension recorded (so you can compare with the manifest total).
- [ ] Each input routed to a script and an output directory.
- [ ] Suspected corrupt / encrypted / zero-byte files noted up front (they will be isolated as errors, not crash the batch).

---

## Stage 2 — Batch document → Markdown (`doc_to_md.py`)

**Goal:** convert every supported document into clean Markdown and a manifest.

### Commands

```bash
# Single file
python scripts/doc_to_md.py report.pdf -o out/md

# Whole folder (recursive), merge into combined.md, extract embedded PDF images
python scripts/doc_to_md.py docs/ -o out/md --recursive --combine --extract-images

# Skip files already converted, cap each document at 20,000 chars
python scripts/doc_to_md.py docs/ -o out/md --recursive --skip-existing --max-chars 20000

# Custom merged filename + machine-readable output
python scripts/doc_to_md.py docs/ -o out/md --combine --combine-name all_docs.md --json

# Ignore tiny embedded PDF images (icons/decoration)
python scripts/doc_to_md.py docs/ -o out/md --recursive --extract-images --min-image-px 64
```

### Options

| Option | Default | When to change it |
|--------|---------|-------------------|
| `input` | required | File or directory |
| `-o, --out` | `doc_md_out` | Put outputs in a project folder such as `out/md` |
| `-r, --recursive` | off | Input is a directory with subfolders |
| `--combine` | off | User wants one file to read / feed to an LLM |
| `--combine-name` | `combined.md` | Custom merged file name |
| `--skip-existing` | off | Re-running; keeps already-converted `.md` (still used in `--combine`) |
| `--max-chars N` | no limit | Truncate each document to N characters (0 = no limit) |
| `--extract-images` | off | PDFs may contain useful photos/charts; pulls embedded raster images |
| `--min-image-px N` | `32` | Raise to skip small icons; lower to keep small figures |
| `--json` | off | Machine-readable manifest on stdout (progress on stderr) |

### What it does

1. Collects supported files (sorted; hidden files skipped; subfolders mirrored in `--out`).
2. Converts each with `MarkItDown().convert(path)` → normalises newlines,
   strips trailing spaces, collapses blank runs, turns PDF form-feeds (`\f`)
   into Markdown horizontal rules (`---`).
3. Applies `--max-chars` per document (adds an HTML comment with the number of
   omitted characters).
4. `--extract-images` on PDFs: writes embedded images to
   `<out>/<same-subfolder>/<stem>_images/pageNNN_imgNN.<ext>` (deduplicated by
   xref, images smaller than `--min-image-px` skipped). Clean PDFs with no
   embedded raster images get `images_note` pointing to `pdf_to_images.py`.
5. `--combine`: writes the merged file with a clickable TOC
   (`1. [title](#anchor)`), `<a id="…"></a>` anchors, `---` separators and
   `## N. title` headings.
6. Writes `doc_manifest.json`; **one corrupt file never aborts the batch** —
   its `status` is `"error"`, `error` holds the exception text, and the exit
   code stays `0`.

### Outputs to read and trust

```text
out/md/
├── combined.md            # only with --combine
├── doc_manifest.json
├── report.md              # one .md per input (subdirs preserved)
├── report_images/page001_img01.png   # only with --extract-images
└── sub/deck.md
```

`doc_manifest.json` top-level keys:
`generator`, `version`, `generated_at`, `input`, `out_dir`,
`options{recursive,combine,combine_name,skip_existing,max_chars,extract_images,min_image_px}`,
`summary{total,ok,skipped,errors,total_chars,total_images,elapsed_seconds}`,
`combined` (filename or null),
`items[{input,input_relative,output,status,chars,output_chars,truncated,omitted_chars,images[{page,xref,file,width,height,ext,bytes}],images_note,images_error,error,elapsed_ms}]`.

### Sanity checks before Stage 3

- [ ] `summary.total` equals the number of supported files you inventoried.
- [ ] `summary.errors` contains only genuinely broken/encrypted files; read
      each `items[].error` and report it to the user.
- [ ] Spot-open 1–2 converted `.md` files (especially a PDF and an `.xlsx`) to
      confirm the text is real, not empty or garbled.
- [ ] If a text-light PDF is probably scanned, note that its pages need
      `pdf_to_images.py` (Stage 3).
- [ ] With `--combine`: TOC entry count == number of ok/skipped docs.

---

## Stage 3 — PDF visual page rendering (`pdf_to_images.py`)

**Goal:** turn PDF pages into crisp images for visual inspection, slides,
thumbnails, or downstream OCR/vision work.

### Commands

```bash
# All pages, 150 DPI, PNG -> out/pages/page_001.png ...
python scripts/pdf_to_images.py report.pdf --dpi 150 --out out/pages

# Pages 1-5 and 8 as JPEG, 200 DPI, quality 85
python scripts/pdf_to_images.py deck.pdf --pages 1-5,8 --dpi 200 --format jpg --quality 85 -o out/pages

# Whole folder, recursive (each PDF gets its own subfolder under out/pages/)
python scripts/pdf_to_images.py docs/ --recursive --dpi 100 -o out/pages

# "4-" means page 4 to the end; "1-3,7" mixes ranges and singles (1-indexed)
python scripts/pdf_to_images.py report.pdf --pages 2,4- -o out/pages

# Skip existing images; machine-readable manifest on stdout
python scripts/pdf_to_images.py report.pdf -o out/pages --skip-existing --json
```

### Options

| Option | Default | When to change it |
|--------|---------|-------------------|
| `inputs …` | required | One or more PDF files or folders |
| `-o, --out` | `pages_out` | Where images + `pages_manifest.json` go |
| `-r, --recursive` | off | Input folder has nested PDFs |
| `--pages` | `all` | 1-indexed spec: `all`, `1-5`, `1,3,7-9`, `4-`; out-of-range pages warn & are skipped |
| `--dpi` | `150` | `72–100` for previews, `150` for reading, `200–300` for print/OCR (36–600 allowed) |
| `--format` | `png` | `jpg` for smaller files, `webp` for web |
| `--quality` | `90` | 1–100 for jpg/webp |
| `--prefix` | `page_` | Rename output pattern (`slide_` → `slide_001.png`) |
| `--skip-existing` | off | Re-run only missing pages |
| `--json` | off | Manifest JSON on stdout |

### Output layout

- **Single PDF** → images directly under `--out`:
  `page_001.png` … plus `pages_manifest.json`.
- **Multiple PDFs / a folder** → one subfolder per PDF:
  `<out>/<pdf-stem>/page_001.png` … plus `<out>/pages_manifest.json`.

`pages_manifest.json`: `generator`, `version`, `generated_at`, `out_dir`,
`options{pages,dpi,format,quality,prefix,recursive,skip_existing}`, `summary{total_pdfs,ok,errors,pages_rendered,elapsed_seconds}`,
`pdfs[{input,output_dir,status,page_count,pages_requested,pages[{page,file,width,height,bytes,dpi,skipped}],error,elapsed_ms}]`.

Corrupt, zero-byte or password-protected PDFs become `status: "error"` with
`error` text; the batch continues and exits `0`.

### Sanity checks before Stage 4

- [ ] `summary.pages_rendered` matches the pages you asked for (minus skipped).
- [ ] `pdfs[].error` reported for any broken/encrypted file.
- [ ] Open the first page image (and any page containing a figure) with an
      image viewer / `read_file` and confirm it is legible, not blank or rotated.
- [ ] Page dimensions ≈ `page_points / 72 × dpi` (e.g. A4 at 150 DPI ≈ 1240×1754).

---

## Stage 4 — Batch image cutout / trim / resize / contact sheet (`image_batch.py`)

**Goal:** process a folder (or single file) of images in one pass and produce a
labelled contact sheet for visual QA.

### Commands

```bash
# The standard combo: AI cutout -> alpha trim -> 1:1 transparent PNG -> contact sheet
python scripts/image_batch.py photos/ --cutout --trim --aspect 1:1 \
  --format png --contact-sheet out/images/contact_sheet.png -o out/images

# Product card: cutout + 800x800 canvas (contain) + white background JPG + prefix
python scripts/image_batch.py assets/ --cutout --trim --resize 800x800 --fit contain \
  --bg "#FFFFFF" --format jpg --quality 90 --prefix card_ -o out/products

# Vertical 9:16 cover frame at max side 1920, WebP
python scripts/image_batch.py hero.jpg --aspect 9:16 --max-side 1920 --fit cover \
  --format webp --quality 88 -o out/stories

# Only trim transparent / uniform borders (scans, screenshots)
python scripts/image_batch.py scans/ --trim --skip-existing -o out/trimmed

# Finer hair/edge matting (needs ~2 GB+ RAM)
python scripts/image_batch.py portrait.jpg --cutout --alpha-matting --post-process-mask -o out/cutouts

# Recursive folder + prefix + skip-existing + JSON
python scripts/image_batch.py shop/ --recursive --cutout --trim --aspect 1:1 \
  --prefix prod_ --skip-existing --json -o out/shop

# List rembg model names
python scripts/image_batch.py --list-models
```

### Processing order (fixed)

`cutout (rembg)` → `trim` → `canvas (aspect / resize / max-side × contain|cover)` →
`background composite / flatten` → `save` → `contact sheet`.

### Options reference

**Inputs / general**

| Option | Default | Notes |
|--------|---------|-------|
| `inputs …` | required | Image files and/or folders (`.png .jpg .jpeg .webp .bmp .tif .tiff`) |
| `-o, --out` | `image_out` | Output folder + `images_manifest.json` |
| `-r, --recursive` | off | Recurse into subfolders; subfolder layout is mirrored in `--out` |
| `--prefix` | `""` | Prefix for output filenames (`card_` → `card_face.png`) |
| `--skip-existing` | off | Keep existing outputs; they still appear in manifest/contact sheet |
| `--format` | png if `--cutout`, else same as input | `png` / `webp` / `jpg` |
| `--quality` | `90` | 1–100 for jpg / webp |
| `--json` | off | Manifest JSON on stdout (progress to stderr) |

**Cutout (`--cutout`)**

| Option | Default | Notes |
|--------|---------|-------|
| `--model` | `u2net` | See model table below; weights cached in `~/.u2net` (`$U2NET_HOME`) |
| `--alpha-matting` | off | Finer hair/edge detail; slower and **needs ~2 GB+ RAM** (pymatting) |
| `--alpha-matting-fg` / `-bg` | `240` / `10` | Alpha matting thresholds |
| `--alpha-matting-erode` | `10` | Alpha matting erosion size |
| `--post-process-mask` | off | Clean small holes/noise in the mask |
| `--list-models` | — | Prints common models and exits |

Model choice:

| Model | Best for | Size |
|-------|----------|------|
| `u2net` (default) | general subjects, people, products | ~168 MB |
| `u2netp` | quick tests / low bandwidth | ~4.7 MB |
| `isnet-general-use` | sharper edges on products/objects | ~170 MB |
| `isnet-anime` | anime / illustration characters | ~170 MB |
| `u2net_human_seg` | people | ~168 MB |
| `silueta` | small general model | ~43 MB |
| `birefnet-general` | highest quality, slowest | ~900 MB |

**Trim (`--trim`)**

| Option | Default | Notes |
|--------|---------|-------|
| `--trim-mode` | `auto` | `auto` = alpha if the image has transparent pixels, else uniform-colour detection; force `alpha` or `uniform` |
| `--trim-tolerance` | `12` | Per-channel colour tolerance (0–255) for uniform borders (JPEG noise → 10–20) |
| `--trim-alpha-threshold` | `8` | Alpha value above which a pixel counts as content |
| `--trim-pad` | `0` | Keep N px of border around the trimmed content |

In uniform mode the background colour is the per-channel median of the image's
four borders; pixels differing from it by more than the tolerance are content.

**Canvas / size / aspect**

| Option | Default | Notes |
|--------|---------|-------|
| `--resize WxH` | none | **Exact** output canvas (e.g. `800x800`, `1080x1920`); wins over `--aspect` if they disagree (warning) |
| `--max-side N` | none | Cap the long side; without `--aspect` keeps the original ratio |
| `--aspect A:B` | none | `1:1`, `9:16`, `16:9`, `4:3`, any positive `W:H` |
| `--fit` | `contain` | `contain` = scale to fit, pad with transparent/`--bg`; `cover` = scale to fill, center-crop |
| `--allow-upscale` | off | Let `--max-side`/`--aspect` enlarge smaller images |

How the canvas is computed:

| Combination | Resulting canvas |
|-------------|------------------|
| `--resize WxH` | exactly W×H |
| `--aspect 1:1` only | square; long side = trimmed image's long side (no upscale) |
| `--aspect 9:16 --max-side 1920` | 1080×1920 (long side capped at 1920; no upscale unless `--allow-upscale`) |
| `--max-side 1024` only | proportional scale, longest side 1024, no upscale unless `--allow-upscale` |
| none | trimmed image's own size |

**Background / format**

| Option | Default | Notes |
|--------|---------|-------|
| `--bg` | transparent for png/webp, white for jpg | `#RRGGBB`, `#RGB`, `#RRGGBBAA`, `r,g,b`, CSS name (`white`), or `transparent`/`none` |
| `--format` | see above | `jpg` has no alpha: transparency is flattened onto `--bg` (or white) with a warning |

**Contact sheet**

| Option | Default | Notes |
|--------|---------|-------|
| `--contact-sheet PATH` | none | `.png` / `.jpg` / `.webp`; relative paths resolve from the current directory |
| `--contact-cols` | auto (√n, ≤ 4) | Columns in the grid |
| `--thumb-size` | `320` | Square cell size in pixels |

The sheet shows a checkerboard behind transparent outputs, each cell labelled
`#N filename`; failed files get a red `FAILED` cell. CJK labels use an
installed Noto CJK / PingFang / wqy font when found.

### Outputs to read and trust

```text
out/images/
├── contact_sheet.png      # only with --contact-sheet
├── face_front.png         # outputs named <prefix><stem>.<format>; subdirs preserved
├── face_eat.png
└── images_manifest.json
```

`images_manifest.json` top-level keys:
`generator`, `version`, `generated_at`, `input`, `out_dir`,
`options{cutout,model,alpha_matting,post_process_mask,trim,trim_mode,trim_tolerance,trim_alpha_threshold,trim_pad,resize,max_side,aspect,fit,allow_upscale,bg,format,quality,prefix,recursive,skip_existing,contact_sheet,contact_cols,thumb_size}`,
`summary{total,ok,skipped,errors,elapsed_seconds}`,
`contact_sheet{path,width,height,columns,rows,cells,thumb,bytes}`,
`contact_sheet_path`,
`items[{input,input_relative,output,status,format,operations,source{width,height,mode},result{width,height,mode,has_alpha,bytes},cutout,trim{applied,mode,bbox},canvas{width,height,fit,aspect,resize,max_side},background{mode,color},error,elapsed_ms}]`.

### Sanity checks before Stage 5

- [ ] `summary.total` == number of images found; `summary.errors` reviewed.
- [ ] **Open the contact sheet** (use an image viewer / `read_file`) and check
      each cell: subject complete, no leftover background blobs, no clipped
      heads/edges on `cover`, intended background colour.
- [ ] `result.width/height` in the manifest equals the requested canvas.
- [ ] For transparent outputs: `result.has_alpha` is `true` and `mode` is `RGBA`.
- [ ] If the user asked for specific filenames/prefix, confirm `output` paths.

---

## Stage 5 — QA, troubleshooting & delivery

### 5a. Cross-check the manifests

```bash
python - <<'PY'
import json
for p in ["out/md/doc_manifest.json", "out/pages/pages_manifest.json", "out/images/images_manifest.json"]:
    m = json.load(open(p))
    print(p, "->", m.get("summary"))
    for it in m.get("items", m.get("pdfs", [])):
        if it.get("status") == "error":
            print("   ERROR:", it.get("input"), it.get("error"))
PY
```

### 5b. Visual QA

- Open the contact sheet and at least one full-size output.
- Open rendered PDF page images for the pages the user cares about.
- Spot-read 1–2 converted `.md` files and the top of `combined.md`.
- Never hand over files based only on "the script printed done".

### 5c. Troubleshooting table

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| `markitdown is not installed` / `No module named pymupdf` / `No module named rembg` | Script run with system Python, not the venv | `bash scripts/install.sh`, then `.venv/bin/python scripts/…` (or activate `.venv`) |
| `pip install failed` | Offline / proxy / old pip | Check network, retry `bash scripts/install.sh`; try `--system-pip` |
| One file shows `status: "error"` in `doc_manifest.json` | Corrupt, zero-byte or password-protected file | Report it to the user; for encrypted PDFs ask them to remove the password first (do not attempt to guess it) |
| PDF converts to almost empty Markdown | Scanned image-only PDF | Render pages with `pdf_to_images.py`; run OCR/vision on the page images |
| Markdown has `\f`-looking gaps / no images | PDF text conversion only | `--extract-images` for embedded images; `pdf_to_images.py` for whole pages |
| `--combine` produced only some documents | Those files errored | Check `summary.errors` / `items[].error` |
| `combined.md` TOC links don't jump | Viewer has no HTML anchor support | Preview in GitHub / VS Code / Typora; headings and numbers are still correct |
| `--max-chars` cut mid-sentence | Expected truncation | Marker comment shows omitted count; raise/remove the limit for full text |
| `pdf_to_images` renders fewer pages than expected | `--pages` range beyond page count | Out-of-range pages are skipped with a warning; check `page_count` in manifest |
| `FileDataError` on a PDF | Corrupt / not really a PDF | Isolated as an error item; verify the file separately |
| PDF is password-protected | Encrypted | Script records "password-protected"; ask the user to decrypt it |
| rembg model download fails | No access to GitHub Release / proxy | Retry; use `--model u2netp` (4.7 MB) or `--model silueta`; pre-seed `$U2NET_HOME` |
| `--alpha-matting` MemoryError / very slow | pymatting solver needs ~2 GB+ RAM | Drop `--alpha-matting`; keep `--post-process-mask`; try `u2netp`/`silueta` |
| Cutout edge halo / leftover background | Soft or busy background | Add `--alpha-matting` (more RAM) or `--post-process-mask`; try `--model isnet-general-use` |
| `--trim` cut too much / not enough | Tolerance or alpha threshold | Adjust `--trim-tolerance` (10–25 for JPEG) / `--trim-alpha-threshold`; use `--trim-pad 2` |
| Output is all transparent / empty | Thresholds or bad matting | Re-run without `--trim`/`--alpha-matting`; inspect the un-trimmed cutout |
| Output size is not what was asked | `--resize` vs `--aspect` precedence, `--max-side` doesn't upscale | Read `canvas` in the manifest; add `--allow-upscale` or use exact `--resize` |
| `cover` cropped off the subject's head | Center crop | Use `--fit contain` (pads instead) or crop less tightly upstream |
| Transparent PNG became white | `--format jpg` flattening | Use `--format png` or `webp`; `--bg` controls the flatten colour |
| Contact sheet label shows `?` | System lacks CJK font | Install Noto Sans CJK / wqy; numbered labels still identify each file |
| Contact sheet shows `FAILED` cell | That image errored | Read `items[].error` in `images_manifest.json` |

### 5d. Delivery report

Report back with:

- Input inventory (counts by type) and output directories.
- Per script: `summary` numbers (total / ok / skipped / errors), plus the
  exact list of failed files and their error messages.
- Outputs produced: `.md` files, `combined.md`, extracted images, rendered PDF
  pages (page numbers + DPI), processed images (dimensions, format, mode) and
  the contact sheet path.
- What you visually checked (contact sheet, page images, spot-read Markdown).
- Anything left unverified or blocked (e.g. encrypted PDFs, scanned PDFs that
  need OCR).

---

## End-to-end command recipe

```bash
# 0. setup
bash scripts/install.sh && source .venv/bin/activate

# 1. triage: list input types (see Stage 1)

# 2. documents -> Markdown (+ embedded PDF images, merged file)
python scripts/doc_to_md.py docs/ -o out/md --recursive --combine --extract-images

# 3. PDF pages -> images for visual check
python scripts/pdf_to_images.py docs/ -r --dpi 150 -o out/pages

# 4. images -> cutout, trim, square PNG, contact sheet
python scripts/image_batch.py photos/ --cutout --trim --aspect 1:1 \
  --format png --contact-sheet out/images/contact_sheet.png -o out/images

# 5. verify
python - <<'PY'
import json
for p in ["out/md/doc_manifest.json", "out/pages/pages_manifest.json", "out/images/images_manifest.json"]:
    print(p, json.load(open(p))["summary"])
PY
# then visually open out/images/contact_sheet.png and a rendered page
```

## File formats at a glance

- **`doc_manifest.json`**: see Stage 2 ("Outputs to read and trust").
- **`pages_manifest.json`**: see Stage 3.
- **`images_manifest.json`**: see Stage 4.
- **`examples/manifest.example.json`**: one realistic example of each of the
  three manifests, keyed by filename.

## Sister skills

- **`anchor-drift-check`** — AI image/video identity drift gate:
  <https://github.com/liufeng233/anchor-drift-check>. Use it when batch-produced
  character stills must stay consistent with an anchor.
- **`video-remix-pipeline`** — reference-video deconstruction and remix
  (<https://github.com/liufeng233/video-remix-pipeline>); its
  `cutout_batch.py` handles video-asset cutouts.
- **`trend-radar-skill`** — RSSHub / trend monitoring radar
  (<https://github.com/liufeng233/trend-radar-skill>).
- **`web-game-starter`** — scaffolded web mini-games
  (<https://github.com/liufeng233/web-game-starter>).
