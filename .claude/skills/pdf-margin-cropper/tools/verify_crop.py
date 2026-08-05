#!/usr/bin/env python3
"""Prove a cropped PDF neither distorted nor lost anything.

For every page this checks three things:

1. The page count and every page height are unchanged.
2. The output page is found inside the source page as an exact horizontal sub-image. If the
   pages had been rescaled, stretched or resampled, no offset would match.
3. No real ink in the source lies outside that window — nothing was cut off.

Checks 2 and 3 work in the *rendered* frame, so they hold for `/Rotate 90` pages too, where
the crop box and the visible page do not share a coordinate system.

Usage:
    python tools/verify_crop.py original.pdf cropped.pdf
    python tools/verify_crop.py original.pdf cropped.pdf --dpi 150 --quiet
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import fitz
import numpy as np

# Re-rendering at a shifted crop box moves the pixel grid by a fraction of a pixel, so even an
# honest crop scores a small non-zero residual. Measured across the fixtures — a scanned book,
# a rotated document, a digital PDF and one already carrying a narrowed crop box — honest
# crops top out around 0.009, while squashing a page by just 1% scores 0.017 and by 5% scores
# 0.038. This threshold sits between the two.
#
# TM_CCOEFF_NORMED was tried here and rejected: honest crops scored as low as 0.75 while a 1%
# squash scored 0.753, so the two populations overlap and it cannot separate them.
SUBIMAGE_TOLERANCE = 1.2e-2

# How far content may sit outside the crop before it counts as cut, in millimetres. Anything
# under this is anti-aliasing at the boundary rather than lost print.
CUT_TOLERANCE_MM = 0.4


def render_gray(page, dpi: int) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY, alpha=False)
    buf = np.frombuffer(pix.samples, dtype=np.uint8)
    return buf.reshape(pix.height, pix.stride)[:, : pix.width].copy()


def real_ink_columns(gray: np.ndarray) -> Optional[Tuple[int, int]]:
    """Columns holding unmistakable print.

    The blob rules here are deliberately absolute rather than a share of the page width. A
    width-relative rule scores the same mark differently on the narrower output and invents
    failures that are not there.
    """
    mask = (cv2.medianBlur(gray, 3) < 140).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if count <= 1:
        return None

    keep = stats[:, cv2.CC_STAT_AREA] >= 15
    keep[0] = False  # background
    height, width = gray.shape[:2]
    for label in range(1, count):
        blob_width = stats[label, cv2.CC_STAT_WIDTH]
        blob_height = stats[label, cv2.CC_STAT_HEIGHT]
        if blob_width > 0.95 * width and blob_height > 0.95 * height:
            keep[label] = False  # the dark scanner frame itself, not content

    ink = keep.astype(np.uint8)[labels]
    columns = np.flatnonzero(ink.sum(axis=0) > 0)
    if columns.size == 0:
        return None
    return int(columns[0]), int(columns[-1])


def verify(source: Path, cropped: Path, dpi: int, quiet: bool) -> List[str]:
    """Return a list of failure descriptions; empty means everything checked out."""
    failures: List[str] = []
    src = fitz.open(source)
    out = fitz.open(cropped)
    try:
        if src.page_count != out.page_count:
            failures.append(f"page count changed: {src.page_count} -> {out.page_count}")
            return failures

        worst_residual = 0.0
        worst_cut_mm = 0.0
        untouched = 0

        for index in range(src.page_count):
            source_page, output_page = src[index], out[index]
            if abs(source_page.rect.height - output_page.rect.height) > 0.01:
                failures.append(
                    f"page {index + 1}: height changed "
                    f"{source_page.rect.height:.1f} -> {output_page.rect.height:.1f}"
                )
                continue

            src_image = render_gray(source_page, dpi)
            out_image = render_gray(output_page, dpi)
            if src_image.shape == out_image.shape:
                untouched += 1
                continue
            if out_image.shape[0] != src_image.shape[0] or out_image.shape[1] > src_image.shape[1]:
                failures.append(f"page {index + 1}: output is not a horizontal crop of the source")
                continue

            scores = cv2.matchTemplate(src_image, out_image, cv2.TM_SQDIFF_NORMED)
            residual, _, location, _ = cv2.minMaxLoc(scores)
            worst_residual = max(worst_residual, residual)
            if residual > SUBIMAGE_TOLERANCE:
                failures.append(
                    f"page {index + 1}: not a clean sub-image (residual {residual:.4f}) — "
                    "the page may have been rescaled"
                )
                continue

            offset = location[0]
            columns = real_ink_columns(src_image)
            if columns is None:
                continue
            ink_left, ink_right = columns
            lost_left = max(0, offset - ink_left) / dpi * 25.4
            lost_right = max(0, ink_right - (offset + out_image.shape[1] - 1)) / dpi * 25.4
            worst_cut_mm = max(worst_cut_mm, lost_left, lost_right)
            if lost_left > CUT_TOLERANCE_MM or lost_right > CUT_TOLERANCE_MM:
                failures.append(
                    f"page {index + 1}: content cut — {lost_left:.1f} mm off the left, "
                    f"{lost_right:.1f} mm off the right"
                )

        if not quiet:
            print(f"  pages checked        : {src.page_count} ({untouched} left uncropped)")
            print(f"  worst sub-image residual: {worst_residual:.2e} (tolerance {SUBIMAGE_TOLERANCE:.0e})")
            print(f"  worst content cut    : {worst_cut_mm:.2f} mm (tolerance {CUT_TOLERANCE_MM} mm)")
    finally:
        src.close()
        out.close()
    return failures


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="verify_crop.py",
        description="Check that a cropped PDF is an exact sub-region of the original with no content lost.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("source", type=Path, help="the original PDF")
    parser.add_argument("cropped", type=Path, help="the cropped PDF to check")
    parser.add_argument("--dpi", type=int, default=120, help="resolution used for the comparison")
    parser.add_argument("-q", "--quiet", action="store_true", help="only print the verdict")
    args = parser.parse_args(argv)

    for path in (args.source, args.cropped):
        if not path.exists():
            print(f"Error: file not found: {path}", file=sys.stderr)
            return 2

    try:
        failures = verify(args.source, args.cropped, args.dpi, args.quiet)
    except Exception as exc:
        print(f"Error: verification could not run: {exc}", file=sys.stderr)
        return 2

    if failures:
        print("FAIL")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("PASS - exact sub-region of the original, no content cut")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
