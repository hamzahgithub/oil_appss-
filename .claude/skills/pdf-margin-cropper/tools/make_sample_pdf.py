#!/usr/bin/env python3
"""Generate a synthetic "scanned book" PDF for exercising pdf_margin_cropper.py.

The output deliberately contains the cases that break naive croppers: asymmetric odd/even
margins, a dark scanner border, page numbers and running headers, a footnote block, a
full-width table, an image that reaches close to the paper edge, tilted pages, speckle
noise and a blank page.

Usage:
    python tools/make_sample_pdf.py sample.pdf
"""

from __future__ import annotations

import random
import sys
from pathlib import Path

import cv2
import fitz
import numpy as np

DPI = 150
PAGE_W, PAGE_H = 1000, 1500  # pixels
FONT = cv2.FONT_HERSHEY_SIMPLEX

WORDS = (
    "the quick brown fox jumps over a lazy dog while margins remain stubbornly wide on "
    "every scanned page of this rather long and quite unnecessary sample paragraph text"
).split()


def paper(width: int, height: int, rng: random.Random) -> np.ndarray:
    """A sheet of off-white paper with scanner grain."""
    base = np.full((height, width), 246, np.uint8)
    noise = np.random.default_rng(rng.randint(0, 10**6)).normal(0, 3.5, (height, width))
    return np.clip(base.astype(np.float32) + noise, 0, 255).astype(np.uint8)


def text_line(canvas, x: int, y: int, width: int, rng: random.Random, scale: float = 0.52) -> None:
    """Draw a ragged line of words that roughly fills ``width`` pixels."""
    cursor = x
    while cursor < x + width - 40:
        word = rng.choice(WORDS)
        (w, _), _ = cv2.getTextSize(word, FONT, scale, 1)
        if cursor + w > x + width:
            break
        cv2.putText(canvas, word, (cursor, y), FONT, scale, 40, 1, cv2.LINE_AA)
        cursor += w + int(9 * scale / 0.52)


def speckle(canvas, rng: random.Random, count: int = 60) -> None:
    """Scatter dust specks, including some out in the margins."""
    height, width = canvas.shape[:2]
    for _ in range(count):
        x = rng.randrange(4, width - 4)
        y = rng.randrange(4, height - 4)
        cv2.circle(canvas, (x, y), rng.choice([1, 1, 1, 2]), rng.randint(60, 140), -1)


def add_border(canvas, rng: random.Random) -> tuple[np.ndarray, int]:
    """Embed the sheet in a dark scanner background, slightly off-centre.

    Returns the padded image and the background grey, so a later tilt can fill the exposed
    corners with the same shade.
    """
    pad_x, pad_y = rng.randint(25, 55), rng.randint(20, 45)
    height, width = canvas.shape[:2]
    shade = rng.randint(18, 45)
    out = np.full((height + 2 * pad_y, width + 2 * pad_x), shade, np.uint8)
    dx = rng.randint(-12, 12)
    dy = rng.randint(-10, 10)
    y0 = np.clip(pad_y + dy, 0, 2 * pad_y)
    x0 = np.clip(pad_x + dx, 0, 2 * pad_x)
    out[y0 : y0 + height, x0 : x0 + width] = canvas
    return out, shade


def tilt(canvas, degrees: float, fill: int = 246) -> np.ndarray:
    """Tilt the whole image, as happens when a sheet lies skewed on the scanner glass."""
    height, width = canvas.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), degrees, 1.0)
    return cv2.warpAffine(
        canvas, matrix, (width, height), flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT, borderValue=fill,
    )


def build_page(number: int, rng: random.Random, rtl: bool = False) -> np.ndarray:
    canvas = paper(PAGE_W, PAGE_H, rng)

    if number == 11:  # a genuinely blank leaf — must be skipped, not mangled
        speckle(canvas, rng, count=12)
        return canvas

    # Recto (odd) pages carry the wider margin on the left, verso pages on the right — and the
    # other way round in a right-to-left book, where the binding is on the other side. Column
    # detection counts ink and knows nothing of scripts, so a page set the other way must come
    # out the same; these pages exist to keep it that way.
    inner, outer = 175, 105
    left = inner if number % 2 == 1 else outer
    right = outer if number % 2 == 1 else inner
    if rtl:
        left, right = right, left
    block = PAGE_W - left - right

    cv2.putText(canvas, "CHAPTER ONE - SAMPLE SCAN", (left, 95), FONT, 0.5, 60, 1, cv2.LINE_AA)
    cv2.line(canvas, (left, 112), (PAGE_W - right, 112), 90, 1)

    y = 175
    while y < PAGE_H - 320:
        if number == 7 and 520 <= y <= 800:
            y += 34
            continue
        text_line(canvas, left, y, block, rng)
        y += 34

    if number == 5:  # footnote block, set slightly wider than the body
        cv2.line(canvas, (left - 18, PAGE_H - 300), (left + 240, PAGE_H - 300), 70, 1)
        for i, fy in enumerate(range(PAGE_H - 272, PAGE_H - 190, 26)):
            text_line(canvas, left - 18, fy, block + 36, rng, scale=0.42)

    if number == 7:  # a table wider than the text block on both sides
        tx0, tx1 = left - 55, PAGE_W - right + 55
        ty0, ty1 = 500, 800
        cv2.rectangle(canvas, (tx0, ty0), (tx1, ty1), 60, 1)
        for row in range(1, 6):
            ry = ty0 + row * (ty1 - ty0) // 6
            cv2.line(canvas, (tx0, ry), (tx1, ry), 60, 1)
        for col in range(1, 4):
            cx = tx0 + col * (tx1 - tx0) // 4
            cv2.line(canvas, (cx, ty0), (cx, ty1), 60, 1)

    if number == 9:  # a figure reaching close to the paper edge
        cv2.rectangle(canvas, (PAGE_W - right - 30, 400), (PAGE_W - 42, 700), 120, -1)
        cv2.rectangle(canvas, (PAGE_W - right - 30, 400), (PAGE_W - 42, 700), 50, 2)

    # Running footer: page number on the outer edge, as books usually set it.
    label = str(number)
    (tw, _), _ = cv2.getTextSize(label, FONT, 0.6, 2)
    outer_right = (number % 2 == 1) != rtl
    px = (PAGE_W - right - tw) if outer_right else left
    cv2.putText(canvas, label, (px, PAGE_H - 90), FONT, 0.6, 50, 2, cv2.LINE_AA)

    speckle(canvas, rng)
    return canvas


STRIP_PAGES = (15, 16)
STRIP_COUNT = 5


def insert_strips(page, canvas: np.ndarray, scale: float) -> None:
    """Place the page as several stacked image strips, the way Word exports a scan.

    This is the layout that catches a cropper out. Each strip is only a fraction of the page
    by area, so an "ignore objects that cover most of the page" rule lets every one of them
    through — yet each strip spans the full width of the *sheet*, blank margins included. A
    detector that believes image bounding boxes will pin the crop to the paper edge and remove
    nothing at all.
    """
    height, width = canvas.shape[:2]
    edges = np.linspace(0, height, STRIP_COUNT + 1).astype(int)
    for index in range(STRIP_COUNT):
        top, bottom = edges[index], edges[index + 1]
        ok, encoded = cv2.imencode(".png", canvas[top:bottom])
        if not ok:
            raise SystemExit("failed to encode page strip")
        page.insert_image(
            fitz.Rect(0, top * scale, width * scale, bottom * scale), stream=encoded.tobytes()
        )


def main(argv: list[str]) -> int:
    out = Path(argv[1]) if len(argv) > 1 else Path("sample.pdf")
    rng = random.Random(20240815)
    doc = fitz.open()
    scale = 72.0 / DPI

    for number in range(1, 17):
        # Pages 15-16 are placed as stacked image strips further down; build them the same way
        # but hand them to insert_strips instead of a single insert_image.
        # The last four pages are laid out right-to-left, like the Arabic books this tool is
        # aimed at, with the binding margin on the opposite side.
        canvas = build_page(number, rng, rtl=number >= 13)
        fill = 246
        # Border first, then tilt: a skewed sheet carries its scanner border with it.
        if number in (2, 3, 6, 9):
            canvas, fill = add_border(canvas, rng)
        if number in (3, 8):
            canvas = tilt(canvas, 1.3 if number == 3 else -1.1, fill)

        height, width = canvas.shape[:2]
        page = doc.new_page(width=width * scale, height=height * scale)
        if number in STRIP_PAGES:
            insert_strips(page, canvas, scale)
        else:
            ok, encoded = cv2.imencode(".png", canvas)
            if not ok:
                raise SystemExit("failed to encode page image")
            page.insert_image(
                fitz.Rect(0, 0, width * scale, height * scale), stream=encoded.tobytes()
            )

    doc.save(out, garbage=3, deflate=True)
    doc.close()
    print(f"Wrote {out} (16 pages)")
    print("  odd pages have the wider margin on the left, even pages on the right")
    print("  pages 2, 6, 9 have a dark scanner border; page 3 has one and is tilted")
    print("  page 3 tilts +1.3 deg, page 8 tilts -1.1 deg")
    print("  page 5 has a footnote block, page 7 a full-width table, page 9 an edge figure")
    print("  page 11 is blank and should be skipped")
    print("  pages 13-16 are laid out right-to-left, with the margins mirrored")
    print("  pages 15-16 arrive as stacked image strips, the way Word exports a scan")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
