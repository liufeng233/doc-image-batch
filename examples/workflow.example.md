# Example workflow — research pack → Markdown + page images + clean product shots

A complete session showing how an Agent uses `doc-image-batch` on a mixed folder.
All commands assume the skill folder is the current directory and the venv was
created with `bash scripts/install.sh` (use `.venv/bin/python`, or activate
`.venv` first).

```text
workspace/
├── inbox/
│   ├── report.pdf            # 3-page PDF with an embedded photo
│   ├── notes.docx            # Word document with a table
│   ├── data.xlsx             # Excel workbook, 2 sheets
│   ├── page.html             # saved web article
│   ├── table.csv
│   ├── readme.txt
│   ├── broken.pdf            # corrupt file (0-byte / truncated download)
│   └── sub/
│       ├── deck.pdf          # 2-page landscape PDF
│       └── nested.csv
└── photos/
    ├── face_front.jpg
    ├── face_eat.jpg
    └── mascot.jpg
```

## Step 1 — inventory the inbox

```bash
find inbox -type f | sort
```

Formats found: PDF, DOCX, XLSX, HTML, CSV, TXT → all handled by `doc_to_md.py`.
PDFs also go through `pdf_to_images.py` so the Agent can look at the pages.
Photos go through `image_batch.py`.

## Step 2 — batch convert documents to Markdown

```bash
.venv/bin/python scripts/doc_to_md.py inbox/ \
  --out out/md --recursive --combine --extract-images
```

```text
[doc_to_md] WARNING: [1/9] broken.pdf FAILED: FileConversionException: File conversion failed after 1 attempts:
 - PdfConverter threw PDFSyntaxError with message: No /Root object! - Is this really a PDF?

[doc_to_md] [2/9] data.xlsx -> data.md (200 chars)
[doc_to_md] [3/9] notes.docx -> notes.md (381 chars)
[doc_to_md] [4/9] page.html -> page.md (248 chars)
[doc_to_md] [5/9] readme.txt -> readme.md (41 chars)
[doc_to_md] [6/9] report.pdf -> report.md (445 chars, 1 images)
[doc_to_md] [7/9] table.csv -> table.md (119 chars)
[doc_to_md] [8/9] sub/deck.pdf -> sub/deck.md (152 chars)
[doc_to_md] [9/9] sub/nested.csv -> sub/nested.md (46 chars)
[doc_to_md] combined 8 document(s) -> out/md/combined.md (1632 chars)
[doc_to_md] done: total=9 ok=8 skipped=0 errors=1 images=1 in 1.61s
[doc_to_md] manifest: out/md/doc_manifest.json
```

Result: exit code **0** even though one file was corrupt — the error is isolated
in `out/md/doc_manifest.json` under `items[0].error`. The embedded photo was
saved to `out/md/report_images/page001_img01.png`.

```text
out/md/
├── combined.md          # TOC + every converted document
├── doc_manifest.json
├── data.md  notes.md  page.md  readme.md  report.md  table.md
├── report_images/page001_img01.png
└── sub/deck.md  sub/nested.md
```

## Step 3 — render PDF pages for visual inspection

```bash
.venv/bin/python scripts/pdf_to_images.py inbox/report.pdf \
  --pages 1-3 --dpi 120 --out out/pages
```

```text
[pdf_to_images] [1/1] report.pdf: 3 page(s) -> out/pages (3 pages in PDF, 120 DPI, png)
[pdf_to_images] done: pdfs=1 ok=1 errors=0 pages_rendered=3 in 0.16s
[pdf_to_images] manifest: out/pages/pages_manifest.json
```

```text
out/pages/
├── page_001.png  page_002.png  page_003.png
└── pages_manifest.json
```

Open `page_001.png` with an image viewer / `read_file` to check layout and
figures before trusting the Markdown text alone.

## Step 4 — batch cutout, trim, square canvas, contact sheet

```bash
.venv/bin/python scripts/image_batch.py photos/ \
  --cutout --trim --aspect 1:1 --format png \
  --contact-sheet out/images/contact_sheet.png \
  --out out/images
```

```text
[image_batch] rembg model: u2net — first use downloads weights to ~/.u2net
[image_batch] [1/3] face_eat.jpg -> face_eat.png 504x504 RGBA (cutout, trim, resize, convert:png, 453 ms)
[image_batch] [2/3] face_front.jpg -> face_front.png 412x412 RGBA (cutout, trim, resize, convert:png, 373 ms)
[image_batch] [3/3] mascot.jpg -> mascot.png 969x969 RGBA (cutout, trim, resize, convert:png, 780 ms)
[image_batch] contact sheet: out/images/contact_sheet.png (2x2 cells, 684x744)
[image_batch] done: total=3 ok=3 skipped=0 errors=0 in 1.79s
[image_batch] manifest: out/images/images_manifest.json
```

```text
out/images/
├── contact_sheet.png       # checkerboard = transparency; one labelled cell per output
├── face_eat.png  face_front.png  mascot.png
└── images_manifest.json
```

Look at `contact_sheet.png` to confirm every subject was kept whole and no
background halo survived.

## Step 5 — a second variant without touching the first outputs

```bash
# Product-card style: white background JPG, exact 800x800 canvas, cover crop
.venv/bin/python scripts/image_batch.py photos/ \
  --cutout --trim --resize 800x800 --fit contain \
  --bg "#FFFFFF" --format jpg --quality 90 --prefix card_ \
  --contact-sheet out/cards/sheet.jpg --out out/cards

# Vertical 9:16 story frame, longest side 1920, WebP
.venv/bin/python scripts/image_batch.py photos/hero.jpg \
  --aspect 9:16 --max-side 1920 --fit cover \
  --format webp --quality 88 --out out/stories
```

## Quality gate

- [ ] `doc_manifest.json`: `summary.errors` lists only the files known to be
      corrupted; every other item has `status: "ok"` and a non-empty `.md`.
- [ ] `combined.md` opens with a TOC whose links match the document headings.
- [ ] `pages_manifest.json`: `summary.pages_rendered` equals the pages requested.
- [ ] `images_manifest.json`: every item has `result.width/height` equal to the
      intended canvas; `contact_sheet` is present when requested.
- [ ] `contact_sheet.png` was opened and inspected visually.
