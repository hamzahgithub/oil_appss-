#!/usr/bin/env python3
"""Turn a phone screenshot of a PDF page into a single-page test PDF.

Handy for checking the cropper against a page from a real book without needing the book: take
a screenshot of the page in your PDF viewer, and this isolates the page from the viewer's
chrome and wraps it as a PDF the cropper can read.

If you marked the screenshot up — drew a box round the part you want kept, say — pass
``--strip-ink red`` so the annotation is erased before the cropper sees it. Otherwise the ink
counts as content and the crop comes out wider than the page really needs. The erased mark's
extent is reported first, which makes it easy to compare what you drew against what the
cropper decides.

Usage:
    python tools/page_from_screenshot.py page.jpg -o real_page.pdf --strip-ink red
    python tools/page_from_screenshot.py page.png --rows 515:2134 --dpi 150
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional, Tuple

import cv2
import fitz
import numpy as np

# Hue ranges in OpenCV's 0-179 scale.  Red straddles the wrap-around, hence two bands.
INK_HUES = {
    "red": ((0, 10), (170, 179)),
    "green": ((40, 85),),
    "blue": ((95, 130),),
    "yellow": ((20, 35),),
}


def find_page_rows(gray: np.ndarray, dark_level: int = 45, min_height: int = 80) -> Tuple[int, int]:
    """Locate the page between the viewer's black letterbox bands.

    A PDF viewer on a phone letterboxes the page: a dark app bar at the top, a dark navigation
    bar at the bottom, and dark bands between pages.  The page itself is the tallest run of
    rows that is not dark.  Falls back to the whole image when nothing dark is found.
    """
    row_mean = gray.mean(axis=1)
    bright = row_mean >= dark_level

    best: Tuple[int, int] = (0, gray.shape[0])
    best_height = 0
    start: Optional[int] = None
    for index, is_bright in enumerate(bright):
        if is_bright and start is None:
            start = index
        elif not is_bright and start is not None:
            if index - start > best_height:
                best, best_height = (start, index), index - start
            start = None
    if start is not None and len(bright) - start > best_height:
        best, best_height = (start, len(bright)), len(bright) - start

    if best_height < min_height:
        return 0, gray.shape[0]
    return best


def strip_annotation(image: np.ndarray, colour: str) -> Tuple[np.ndarray, Optional[Tuple[int, int]]]:
    """Erase hand-drawn ink of the given colour, returning the clean image and its extent."""
    bands = INK_HUES.get(colour)
    if bands is None:
        raise SystemExit(f"unknown ink colour {colour!r}; choose from {', '.join(INK_HUES)}")

    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    mask = np.zeros(hsv.shape[:2], np.uint8)
    for low, high in bands:
        mask |= cv2.inRange(hsv, (low, 90, 70), (high, 255, 255))

    if mask.sum() == 0:
        return image, None

    columns = np.flatnonzero(mask.any(axis=0))
    extent = (int(columns[0]), int(columns[-1]) + 1)

    # Dilate before inpainting so the anti-aliased fringe of the stroke goes too.
    widened = cv2.dilate(mask, np.ones((9, 9), np.uint8))
    return cv2.inpaint(image, widened, 5, cv2.INPAINT_TELEA), extent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="page_from_screenshot.py",
        description="Turn a phone screenshot of a PDF page into a single-page test PDF.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("image", type=Path, help="the screenshot (jpg/png)")
    parser.add_argument("-o", "--output", type=Path, default=None,
                        help="output PDF (default: <image>_page.pdf)")
    parser.add_argument("--rows", default=None, metavar="A:B",
                        help="crop rows A:B instead of detecting the page automatically")
    parser.add_argument("--dpi", type=int, default=150,
                        help="resolution the page is treated as, setting its physical size")
    parser.add_argument("--strip-ink", default=None, choices=sorted(INK_HUES),
                        help="erase hand-drawn annotation of this colour before writing")
    return parser


def main(argv: Optional[list] = None) -> int:
    args = build_parser().parse_args(argv)

    if not args.image.exists():
        print(f"Error: image not found: {args.image}", file=sys.stderr)
        return 2
    image = cv2.imread(str(args.image))
    if image is None:
        print(f"Error: could not read {args.image} as an image.", file=sys.stderr)
        return 2

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if args.rows:
        try:
            top_text, _, bottom_text = args.rows.partition(":")
            top, bottom = int(top_text), int(bottom_text)
        except ValueError:
            print(f"Error: could not parse --rows {args.rows!r}; expected A:B.", file=sys.stderr)
            return 2
    else:
        top, bottom = find_page_rows(gray)
    top = max(0, top)
    bottom = min(image.shape[0], bottom)
    if bottom - top < 40:
        print("Error: the detected page is too short; pass --rows A:B explicitly.", file=sys.stderr)
        return 2

    page = image[top:bottom].copy()
    print(f"page rows {top}:{bottom}  ({page.shape[1]}x{page.shape[0]} px)")

    if args.strip_ink:
        page, extent = strip_annotation(page, args.strip_ink)
        if extent is None:
            print(f"no {args.strip_ink} annotation found")
        else:
            print(f"erased {args.strip_ink} annotation spanning x = {extent[0]}..{extent[1]} px")

    output = args.output or args.image.with_name(args.image.stem + "_page.pdf")
    ok, encoded = cv2.imencode(".png", page)
    if not ok:
        print("Error: failed to encode the page image.", file=sys.stderr)
        return 2

    scale = 72.0 / args.dpi
    height, width = page.shape[:2]
    doc = fitz.open()
    pdf_page = doc.new_page(width=width * scale, height=height * scale)
    pdf_page.insert_image(fitz.Rect(0, 0, width * scale, height * scale), stream=encoded.tobytes())
    doc.save(output, garbage=3, deflate=True)
    doc.close()

    print(f"wrote {output}  ({width * scale:.1f} x {height * scale:.1f} pt at {args.dpi} dpi)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
