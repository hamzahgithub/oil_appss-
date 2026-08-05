---
name: pdf-margin-cropper
description: Crop the unnecessary left and right margins from a scanned PDF so the pages fill more of a phone screen. Use when someone wants to trim side margins, make a scanned book or document readable on mobile, remove wide white borders from PDF pages, or narrow page margins without re-rendering. Preserves top and bottom margins, headers, footers, page numbers, footnotes and tables, and writes a new file rather than touching the original.
---

# PDF side-margin cropper

Narrows each page's `/CropBox` so the text block fills more of the screen. Because only the
CropBox changes, the page content stream and the embedded scan images are carried over
untouched — nothing is stretched, resampled or re-compressed, and the input file is never
written to.

## Setup

```bash
pip install -r requirements.txt
```

`pymupdf`, `numpy` and `opencv-python-headless`. See README.md for Windows instructions.

## How to use it

**Always run the preview first and show it to the user.** Detection is conservative but the
right amount of margin to keep is a matter of taste, and the preview is what makes that
visible before a whole book is processed.

```bash
python pdf_margin_cropper.py book.pdf --preview          # annotated samples, no output PDF
python pdf_margin_cropper.py book.pdf                    # writes book_cropped.pdf
```

The preview writes `book_cropped_preview.pdf`: sample pages with the detected sheet edges in
blue, the detected content in red, the proposed crop in green, and everything that would be
removed shaded grey. Add `--preview-png` to also get individual PNGs, which are easier to
show inline.

Read the run summary back to the user: how many pages were cropped, how many were left
alone and why, and the average width reduction.

## Choosing options

| Situation | Flag |
|---|---|
| Crop is too tight for comfort | `--safety-margin-mm 6` (default 4) |
| User wants more space gained | `--safety-margin-mm 2` |
| Page widths should vary with each page's own content | `--mode per-page` |
| Book has no inner/outer margin difference | `--group all` |
| Suspiciously little was cropped | `--max-crop-percent 25`, or check the preview for a stray mark in the margin |
| Many pages skipped as low confidence | lower `--min-confidence`, or inspect with `--verbose` |
| Scans are visibly tilted | `--deskew` for accurate measurement; add `--deskew-render` to actually straighten |
| Only part of the document | `--pages "1-40,55"` — other pages are copied through unchanged |
| Diagnosing a bad result | `--verbose` prints the per-page measurement table |

## Things worth knowing

- **Top and bottom are never cropped.** Page numbers, running heads, footers and footnotes
  keep their position. If a scan has a dark scanner border along the top or bottom edge, it
  stays; only the left and right bands are removed.
- **Pages are skipped, not guessed at.** A blank page, a page whose detected content is
  implausibly narrow, or one with low detection confidence is copied through unchanged and
  reported in the summary. Cropping fewer pages is always preferred over cutting content.
- **`--deskew-render` is the one lossy option.** Plain `--deskew` only straightens the image
  used for measuring, so the output stays a lossless CropBox edit. `--deskew-render`
  re-rasterises tilted pages at `--render-dpi` to physically straighten them, and drops any
  annotations on those pages. Only reach for it if the user asks for straightened pages.
- **The original is never modified.** The output defaults to `<input>_cropped.pdf`; the tool
  refuses to write over its own input and needs `--force` to replace an existing output.
- Exit code is `0` on success and `2` on a handled error, with a plain-English message.

## Testing a change to the tool

```bash
python tools/make_sample_pdf.py sample.pdf     # synthetic scanned book, 12 pages
python pdf_margin_cropper.py sample.pdf --preview --preview-png
```

The fixture deliberately includes asymmetric odd/even margins, dark scanner borders, tilted
sheets, a footnote block, a full-width table, a figure near the paper edge, margin speckle
and a blank page. After any change, confirm that no page loses content and that page heights
are unchanged.
