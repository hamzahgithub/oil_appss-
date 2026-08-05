#!/usr/bin/env python3
"""Trim unnecessary left/right margins from a scanned PDF for comfortable phone reading.

The tool measures where the printed content actually starts and ends on every page and
then narrows each page's ``/CropBox``.  Cropping the CropBox changes only the *visible*
window of a page: the page content stream, the embedded scan images, their resolution and
their compression are left exactly as they were.  Nothing is stretched, resized, resampled
or re-encoded, and the source file is never written to.

Top and bottom margins are never touched, so page numbers, running headers, footers and
footnotes keep their position on the page.

Run with ``--help`` for the full option list, or read README.md for a walkthrough.
"""

from __future__ import annotations

import argparse
import dataclasses
import math
import os
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

# --------------------------------------------------------------------------------------
# Dependencies
# --------------------------------------------------------------------------------------

_MISSING: List[str] = []

try:
    import fitz  # PyMuPDF
except ImportError:  # pragma: no cover - environment dependent
    fitz = None  # type: ignore[assignment]
    _MISSING.append("pymupdf")

try:
    import numpy as np
except ImportError:  # pragma: no cover - environment dependent
    np = None  # type: ignore[assignment]
    _MISSING.append("numpy")

try:
    import cv2
except ImportError:  # pragma: no cover - environment dependent
    cv2 = None  # type: ignore[assignment]
    _MISSING.append("opencv-python-headless")


def _require_dependencies() -> None:
    """Abort with an actionable message when a third-party package is missing."""
    if _MISSING:
        raise CropperError(
            "Missing required package(s): "
            + ", ".join(_MISSING)
            + "\nInstall them with:\n    pip install -r requirements.txt"
        )


# --------------------------------------------------------------------------------------
# Units and small helpers
# --------------------------------------------------------------------------------------

POINTS_PER_MM = 72.0 / 25.4


def mm_to_pt(millimetres: float) -> float:
    return millimetres * POINTS_PER_MM


def pt_to_mm(points: float) -> float:
    return points / POINTS_PER_MM


def clamp(value: float, low: float, high: float) -> float:
    return low if value < low else high if value > high else value


class CropperError(Exception):
    """Fatal, user-facing error.  Raised instead of printing a traceback."""


# --------------------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------------------


@dataclass
class CropConfig:
    """Every tunable used by the detection and decision stages."""

    # What to crop and how uniformly.
    mode: str = "uniform"  # "uniform" | "per-page"
    group: str = "odd-even"  # "odd-even" | "all"
    safety_margin_mm: float = 4.0
    max_crop_percent: float = 18.0
    min_gain_percent: float = 1.0

    # Detection.
    dpi: int = 150
    ink_threshold: float = 0.82  # fraction of local background brightness
    column_ink_ratio: float = 0.0015  # min inked pixels per column, as a share of height
    min_ink_percent: float = 0.02  # below this the page counts as blank
    min_content_width_percent: float = 35.0
    min_confidence: float = 0.55
    use_text_layer: bool = True
    outlier_percentile: float = 2.0

    # Deskew.
    deskew: bool = False
    deskew_render: bool = False
    max_skew_deg: float = 5.0
    deskew_min_angle: float = 0.15
    render_dpi: int = 300

    # Preview.
    preview: bool = False
    preview_pages: int = 6
    preview_dpi: int = 120
    preview_png: bool = False

    # Misc.
    pages: Optional[Set[int]] = None  # 0-based indices, None = every page
    verbose: bool = False
    quiet: bool = False

    @property
    def safety_pt(self) -> float:
        return mm_to_pt(self.safety_margin_mm)


# --------------------------------------------------------------------------------------
# Per-page data
# --------------------------------------------------------------------------------------


@dataclass
class PageMeasurement:
    """What detection found on one page.  All lengths are points in *displayed* space.

    ``paper``/``content`` describe the page as it is stored — still tilted, if it is —
    which is the frame the lossless crop-box path works in.  ``paper_straight`` and
    ``content_straight`` describe the same edges after the tilt is taken out, which is the
    frame ``--deskew-render`` works in.  On an untilted page the two pairs are identical.
    """

    index: int  # 0-based
    width_pt: float
    height_pt: float
    paper: Optional[Tuple[float, float]] = None  # detected sheet edges (x0, x1)
    content: Optional[Tuple[float, float]] = None  # detected content edges (x0, x1)
    paper_straight: Optional[Tuple[float, float]] = None
    content_straight: Optional[Tuple[float, float]] = None
    confidence: float = 0.0
    skew_deg: float = 0.0
    source: str = ""  # which signals contributed
    reason: str = ""  # why the page is not usable
    capped: bool = False  # --max-crop-percent, not the content, decided this page's crop

    def straightened(self) -> "PageMeasurement":
        """This measurement re-expressed in the deskewed frame."""
        if not self.skew_deg or self.content_straight is None:
            return self
        return dataclasses.replace(
            self,
            content=self.content_straight,
            paper=self.paper_straight if self.paper_straight is not None else self.paper,
        )

    @property
    def usable(self) -> bool:
        return self.content is not None and not self.reason

    @property
    def left_margin_pt(self) -> float:
        """Blank space to the left of the content, in points."""
        assert self.content is not None
        return self.content[0]

    @property
    def right_margin_pt(self) -> float:
        """Blank space to the right of the content, in points."""
        assert self.content is not None
        return self.width_pt - self.content[1]


@dataclass
class PageResult:
    """What actually happened to one page."""

    index: int
    cropped: bool
    reason: str = ""
    old_width_pt: float = 0.0
    new_width_pt: float = 0.0
    removed_left_pt: float = 0.0
    removed_right_pt: float = 0.0
    deskewed: bool = False

    @property
    def reduction_percent(self) -> float:
        if not self.old_width_pt:
            return 0.0
        return 100.0 * (self.old_width_pt - self.new_width_pt) / self.old_width_pt


@dataclass
class RunSummary:
    results: List[PageResult] = field(default_factory=list)
    measurements: List[PageMeasurement] = field(default_factory=list)
    uniform_bounds: Dict[str, Tuple[float, float]] = field(default_factory=dict)
    elapsed_s: float = 0.0
    input_path: Optional[Path] = None
    output_path: Optional[Path] = None


# --------------------------------------------------------------------------------------
# Progress reporting
# --------------------------------------------------------------------------------------


class Progress:
    """Minimal dependency-free progress bar; uses tqdm only when already installed."""

    def __init__(self, total: int, label: str, quiet: bool = False) -> None:
        self.total = max(total, 1)
        self.label = label
        self.quiet = quiet
        self.count = 0
        self._tqdm = None
        self._tty = sys.stderr.isatty()
        self._last_pct = -1
        if quiet:
            return
        try:  # optional, purely cosmetic
            from tqdm import tqdm  # type: ignore

            self._tqdm = tqdm(total=self.total, desc=label, unit="page", leave=False)
        except ImportError:
            self._tqdm = None

    def advance(self, step: int = 1) -> None:
        self.count += step
        if self.quiet:
            return
        if self._tqdm is not None:
            self._tqdm.update(step)
            return
        pct = int(100 * self.count / self.total)
        if self._tty:
            filled = int(30 * self.count / self.total)
            bar = "#" * filled + "-" * (30 - filled)
            sys.stderr.write(f"\r{self.label} [{bar}] {self.count}/{self.total} ({pct}%)")
            sys.stderr.flush()
        elif pct >= self._last_pct + 10:
            self._last_pct = pct - (pct % 10)
            sys.stderr.write(f"{self.label}: {pct}% ({self.count}/{self.total})\n")
            sys.stderr.flush()

    def close(self) -> None:
        if self.quiet:
            return
        if self._tqdm is not None:
            self._tqdm.close()
            return
        if self._tty:
            sys.stderr.write("\r" + " " * 78 + "\r")
            sys.stderr.flush()


# --------------------------------------------------------------------------------------
# Rendering and image preparation
# --------------------------------------------------------------------------------------


def render_gray(page, dpi: int):
    """Rasterise a page to an 8-bit greyscale array.

    The pixmap covers ``page.rect`` — the *displayed* (rotation-applied) crop box — so
    pixel column 0 is the left edge as a reader sees it.  Returns the array plus the
    pixels-per-point zoom factor.
    """
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY, alpha=False)
    buf = np.frombuffer(pix.samples, dtype=np.uint8)
    img = buf.reshape(pix.height, pix.stride)[:, : pix.width]
    zoom = pix.width / page.rect.width if page.rect.width else 1.0
    return np.ascontiguousarray(img), zoom


def normalize_illumination(gray):
    """Flatten uneven scanner lighting so a single ink threshold works page-wide."""
    sigma = max(gray.shape) / 40.0
    background = cv2.GaussianBlur(gray, (0, 0), sigmaX=sigma, sigmaY=sigma)
    background = np.maximum(background, 1)
    normalized = cv2.divide(gray, background, scale=255)
    return normalized


def build_ink_mask(normalized, cfg: CropConfig):
    """Binary mask of printed content: 1 where the page is meaningfully darker than paper."""
    cutoff = int(round(clamp(cfg.ink_threshold, 0.1, 0.99) * 255))
    mask = (normalized < cutoff).astype(np.uint8)
    return mask


def denoise_mask(mask, dpi: int):
    """Drop the finest scanner speckle so a single dust grain cannot block the crop."""
    kernel = np.ones((2, 2), np.uint8)
    cleaned = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)

    # Remove connected components too small to be real print at this resolution.
    scale = (dpi / 150.0) ** 2
    min_area = max(3, int(round(6 * scale)))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(cleaned, connectivity=8)
    if count <= 1:
        return cleaned
    keep = stats[:, cv2.CC_STAT_AREA] >= min_area
    keep[0] = False  # background label
    lookup = keep.astype(np.uint8)
    return lookup[labels]


def content_mask(mask, dpi: int):
    """Keep only marks substantial enough to be real content.

    Scanned margins are rarely empty: dust, punch holes, edge shadows and JPEG mottling all
    leave specks that would otherwise define the content edge and block any cropping.
    Neighbouring ink is first merged into words and rules, then a blob has to be either
    reasonably large or clearly extended in one direction — which keeps page numbers,
    footnote markers, hairline table rules and figure borders while discarding grit.

    Returns the filtered mask, falling back to the input when nothing survives (a very
    sparse page is better measured leniently than declared empty).
    """
    scale = dpi / 150.0
    merge_x = max(3, int(round(6 * scale)))
    merge_y = max(1, int(round(2 * scale)))
    merged = cv2.dilate(mask, np.ones((merge_y, merge_x), np.uint8))

    count, labels, stats, _ = cv2.connectedComponentsWithStats(merged, connectivity=8)
    if count <= 1:
        return mask

    areas = stats[:, cv2.CC_STAT_AREA]
    widths = stats[:, cv2.CC_STAT_WIDTH]
    heights = stats[:, cv2.CC_STAT_HEIGHT]
    min_area = max(12, int(round(90 * scale * scale)))
    min_extent = max(4, int(round(10 * scale)))

    keep = (areas >= min_area) & (np.maximum(widths, heights) >= min_extent)
    keep[0] = False  # background label
    if not keep.any():
        return mask
    return (keep.astype(np.uint8)[labels] * mask).astype(np.uint8)


def detect_paper_region(gray):
    """Locate the physical sheet inside any dark scanner border.

    Returns ``(inner, sheet)``, two 0/1 masks, or ``None`` when no convincing sheet is found
    (in which case the caller falls back to the whole rendered page).

    The sheet is a filled area rather than a pair of x-limits on purpose: a dark border above
    and below the paper would otherwise be counted as ink in *every* column and make the page
    look full-width.

    The two masks serve different jobs, and conflating them causes a subtle bug. ``inner`` is
    eroded slightly and is what the ink mask is restricted to, so the dark-to-white transition
    at the paper edge is not read as a printed rule. ``sheet`` is the region as found, and is
    what limits how far the crop may reach. Using the eroded mask as that limit would shave a
    further millimetre of real paper off every time the tool was run on its own output, since
    each pass would erode the new edge again.
    """
    height, width = gray.shape[:2]
    smoothed = cv2.medianBlur(gray, 5)
    paper_level = float(np.percentile(smoothed, 95))
    cutoff = int(round(max(50.0, paper_level * 0.6)))
    _, bright = cv2.threshold(smoothed, cutoff, 255, cv2.THRESH_BINARY)

    kernel_size = max(3, (min(height, width) // 50) | 1)
    kernel = np.ones((kernel_size, kernel_size), np.uint8)
    bright = cv2.morphologyEx(bright, cv2.MORPH_CLOSE, kernel)

    contours, _ = cv2.findContours(bright, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    largest = max(contours, key=cv2.contourArea)
    x, y, w, h = cv2.boundingRect(largest)

    # Only trust it if it really looks like a full sheet.
    if w < 0.5 * width or h < 0.5 * height:
        return None
    if (w * h) < 0.35 * width * height:
        return None

    sheet = np.zeros((height, width), np.uint8)
    cv2.drawContours(sheet, [largest], -1, 1, thickness=-1)

    inset = max(2, int(round(0.006 * min(height, width))))
    inner = cv2.erode(sheet, np.ones((2 * inset + 1, 2 * inset + 1), np.uint8))
    if not inner.any():
        return None
    return inner, sheet


# --------------------------------------------------------------------------------------
# Skew estimation
# --------------------------------------------------------------------------------------


def _rotate(image, degrees: float, border_value: int = 0):
    """Rotate about the image centre, filling the exposed corners with ``border_value``.

    Binary masks are resampled with nearest-neighbour so they stay strictly 0/1; greyscale
    and colour images get cubic interpolation.  The fill value is expanded to match the
    channel count, otherwise OpenCV would tint the exposed corners of a colour page.
    """
    height, width = image.shape[:2]
    centre = (width / 2.0, height / 2.0)
    matrix = cv2.getRotationMatrix2D(centre, degrees, 1.0)
    is_mask = image.dtype == np.uint8 and image.ndim == 2 and image.max() <= 1
    channels = 1 if image.ndim == 2 else image.shape[2]
    return cv2.warpAffine(
        image,
        matrix,
        (width, height),
        flags=cv2.INTER_NEAREST if is_mask else cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(border_value,) * channels,
    )


def _profile_score(mask) -> float:
    """Sharpness of the horizontal projection profile — maximal when text lines are level."""
    profile = mask.sum(axis=1).astype(np.float64)
    diff = np.diff(profile)
    return float((diff * diff).sum())


def estimate_skew_deg(mask, cfg: CropConfig) -> float:
    """Estimate page tilt in degrees (positive = counter-clockwise correction needed)."""
    if mask.sum() < 200:
        return 0.0

    # Work on a small copy: skew estimation does not need full resolution.
    height, width = mask.shape[:2]
    target_width = 700
    if width > target_width:
        scale = target_width / width
        small = cv2.resize(
            mask, (target_width, max(1, int(height * scale))), interpolation=cv2.INTER_AREA
        )
        small = (small > 0).astype(np.uint8)
    else:
        small = mask

    limit = abs(cfg.max_skew_deg)
    if limit <= 0:
        return 0.0

    def best_of(candidates: Sequence[float]) -> Tuple[float, float]:
        best_angle, best_score = 0.0, -1.0
        for angle in candidates:
            score = _profile_score(_rotate(small, angle, border_value=0))
            if score > best_score:
                best_angle, best_score = float(angle), score
        return best_angle, best_score

    coarse, _ = best_of(np.arange(-limit, limit + 0.5, 0.5))
    fine, _ = best_of(np.arange(coarse - 0.5, coarse + 0.55, 0.1))
    return 0.0 if abs(fine) > limit else round(fine, 2)


def widen_for_skew(x0: float, x1: float, height: float, skew_deg: float) -> Tuple[float, float]:
    """Map bounds measured on a deskewed image back onto the original tilted page.

    Rotating a box of the given height by ``skew_deg`` about the page centre widens its
    horizontal extent by ``height * |sin angle|`` in total, half on each side.  Adding that
    back guarantees the tilted corners of the text block stay inside the crop.
    """
    if not skew_deg:
        return x0, x1
    allowance = abs(math.sin(math.radians(skew_deg))) * height / 2.0
    return x0 - allowance, x1 + allowance


# --------------------------------------------------------------------------------------
# Content detection
# --------------------------------------------------------------------------------------


def content_bounds_px(mask, x_lo: int, x_hi: int, cfg: CropConfig) -> Optional[Tuple[int, int]]:
    """Leftmost and rightmost inked column inside ``[x_lo, x_hi)``.

    The whole page height is scanned, so a footnote, a marginal note, a centred page number
    or a full-width table anywhere on the page constrains the result.
    """
    height = mask.shape[0]
    window = mask[:, x_lo:x_hi]
    if window.size == 0:
        return None
    columns = window.sum(axis=0)
    min_ink = max(2, int(round(cfg.column_ink_ratio * height)))
    inked = np.flatnonzero(columns >= min_ink)
    if inked.size == 0:
        return None
    return int(inked[0]) + x_lo, int(inked[-1]) + 1 + x_lo


def band_agreement(mask, x_lo: int, x_hi: int, bands: int = 8) -> float:
    """How consistently the body of the page shares the same left and right edges.

    A well-behaved text block scores near 1.0.  A page whose bands disagree wildly — a
    diagonal scan artefact, a smear across the gutter — scores low and loses confidence.

    Only bands carrying a substantial share of the page's ink take part.  Bands holding
    nothing but a running header or a lone page number are legitimately far narrower than
    the text block, and counting them would make an ordinary book page look inconsistent.
    """
    height = mask.shape[0]
    width = max(1, x_hi - x_lo)
    if height < bands * 4 or width < 8:
        return 1.0

    edges = np.linspace(0, height, bands + 1).astype(int)
    profiles = []
    for i in range(bands):
        band = mask[edges[i] : edges[i + 1], x_lo:x_hi]
        if band.size == 0:
            continue
        columns = band.sum(axis=0)
        profiles.append((int(columns.sum()), columns, edges[i + 1] - edges[i]))

    inks = [ink for ink, _, _ in profiles if ink > 0]
    if not inks:
        return 1.0
    threshold = 0.35 * float(np.median(inks))

    starts, ends = [], []
    for ink, columns, band_height in profiles:
        if ink < threshold:
            continue  # header-only / footer-only / mostly blank band
        min_ink = max(1, int(round(0.004 * band_height)))
        inked = np.flatnonzero(columns >= min_ink)
        if inked.size == 0:
            continue
        starts.append(float(inked[0]))
        ends.append(float(inked[-1]))

    if len(starts) < 2:
        return 1.0
    spread = (np.percentile(starts, 90) - np.percentile(starts, 10)) + (
        np.percentile(ends, 90) - np.percentile(ends, 10)
    )
    return float(clamp(1.0 - spread / (0.30 * width), 0.0, 1.0))


def text_layer_bounds(page) -> Optional[Tuple[float, float]]:
    """Content extent taken from the PDF's text layer, when it has one.

    Many scanned books carry an OCR text layer, and where present it describes the text
    region more reliably than thresholding can: OCR words are known text even where the ink
    is too faint for the pixel pass to be sure of.

    Only words count here. Images and vector drawings are deliberately ignored, because they
    are *rendered onto the page* — the pixel pass already sees precisely what they draw,
    while their declared bounding boxes also cover whatever blank padding surrounds that
    content, which is exactly the margin this tool exists to remove. A scan exported from a
    word processor is the case that punishes getting this wrong: the page arrives sliced into
    several image strips, each one only a tenth of the page by area but each spanning the full
    width of the *sheet*. Trusting those boxes pins the crop to the paper edge and leaves the
    margin untouched.
    """
    page_width = page.rect.width
    page_height = page.rect.height
    if page_width <= 0 or page_height <= 0:
        return None

    rotation = page.rotation_matrix
    x0, x1 = math.inf, -math.inf

    def consider(rect) -> None:
        nonlocal x0, x1
        rect = fitz.Rect(rect) * rotation
        rect.normalize()
        if rect.is_empty or rect.is_infinite:
            return
        if rect.width < 0.4 or rect.height < 1.0:
            return  # degenerate OCR artefact
        x0 = min(x0, rect.x0)
        x1 = max(x1, rect.x1)

    try:
        for word in page.get_text("words"):
            consider(word[:4])
    except Exception:
        pass

    if x0 is math.inf or x1 <= x0:
        return None
    return clamp(x0, 0.0, page_width), clamp(x1, 0.0, page_width)


def measure_page(page, cfg: CropConfig) -> PageMeasurement:
    """Run the full detection pipeline on one page and report what was found."""
    width_pt = page.rect.width
    height_pt = page.rect.height
    measurement = PageMeasurement(index=page.number, width_pt=width_pt, height_pt=height_pt)

    if width_pt <= 0 or height_pt <= 0:
        measurement.reason = "degenerate page size"
        return measurement

    gray, zoom = render_gray(page, cfg.dpi)
    if gray.size == 0:
        measurement.reason = "page could not be rasterised"
        return measurement
    img_h, img_w = gray.shape[:2]

    def build_mask(gray_image, sheet):
        """Ink mask restricted to the sheet, with grit and stray specks removed."""
        raw = denoise_mask(build_ink_mask(normalize_illumination(gray_image), cfg), cfg.dpi)
        if sheet is not None:
            raw = raw * sheet  # a dark scanner border is not content
        return content_mask(raw, cfg.dpi)

    def sheet_columns(sheet):
        """Full horizontal span of the sheet — the window content is searched in."""
        if sheet is None:
            return 0, img_w
        columns = np.flatnonzero(sheet.any(axis=0))
        if columns.size == 0:
            return 0, img_w
        return int(columns[0]), int(columns[-1]) + 1

    def sheet_core_columns(sheet, fallback):
        """Largest span in which the sheet covers virtually the whole page height.

        A sheet lying askew on the platen has corners that poke beyond the rest of it, so
        its bounding box still contains wedges of scanner background.  Cropping to the span
        that is sheet all the way down removes those wedges; the little white paper it
        gives up at the top and bottom carries nothing, and detected content always
        overrides this bound anyway.
        """
        if sheet is None:
            return fallback
        coverage = sheet.sum(axis=0)
        if coverage.max() == 0:
            return fallback
        columns = np.flatnonzero(coverage >= 0.9 * coverage.max())
        if columns.size == 0:
            return fallback
        return int(columns[0]), int(columns[-1]) + 1

    paper = detect_paper_region(gray)
    region, sheet = paper if paper is not None else (None, None)
    mask = build_mask(gray, region)

    # Optional deskew: straighten the *detection* image so the measurement describes the
    # true text block rather than its tilted bounding box.  The angle is estimated from
    # the masked ink, because the straight edges of a scanner border would otherwise
    # dominate the projection profile and hide the tilt of the text itself.
    skew = 0.0
    if cfg.deskew:
        skew = estimate_skew_deg(mask, cfg)
        if abs(skew) >= cfg.deskew_min_angle:
            gray = _rotate(gray, skew, border_value=255)
            if region is not None:
                region = _rotate(region, skew, border_value=0)
                sheet = _rotate(sheet, skew, border_value=0)
            mask = build_mask(gray, region)
        else:
            skew = 0.0
    measurement.skew_deg = skew

    px0, px1 = sheet_columns(region)
    if sheet is not None:
        # The crop limit comes from the sheet as found, not the eroded copy used for masking.
        core0, core1 = sheet_core_columns(sheet, sheet_columns(sheet))
        measurement.paper_straight = (core0 / zoom, core1 / zoom)
        measurement.paper = widen_for_skew(core0 / zoom, core1 / zoom, height_pt, skew)

    ink_pixels = int(mask.sum())
    sheet_area = max(1, (px1 - px0) * img_h)
    if ink_pixels < (cfg.min_ink_percent / 100.0) * sheet_area:
        measurement.reason = "blank or near-blank page"
        return measurement

    bounds = content_bounds_px(mask, px0, px1, cfg)
    if bounds is None:
        measurement.reason = "no content detected"
        return measurement

    straight_x0, straight_x1 = bounds[0] / zoom, bounds[1] / zoom
    pixel_x0, pixel_x1 = widen_for_skew(straight_x0, straight_x1, height_pt, skew)
    sources = ["pixels"]

    content_x0, content_x1 = pixel_x0, pixel_x1
    if cfg.use_text_layer:
        text_bounds = text_layer_bounds(page)
        if text_bounds is not None:
            # Union of both signals: whichever reaches further out wins, so content seen by
            # only one of them can never be cropped away.
            content_x0 = min(content_x0, text_bounds[0])
            content_x1 = max(content_x1, text_bounds[1])
            straight_x0 = min(straight_x0, text_bounds[0])
            straight_x1 = max(straight_x1, text_bounds[1])
            sources.append("text-layer")

    content_x0 = clamp(content_x0, 0.0, width_pt)
    content_x1 = clamp(content_x1, 0.0, width_pt)
    if content_x1 <= content_x0:
        measurement.reason = "inconsistent content bounds"
        return measurement
    measurement.content_straight = (
        clamp(straight_x0, 0.0, width_pt),
        clamp(straight_x1, 0.0, width_pt),
    )

    # Confidence: enough printed rows, and horizontal bands that broadly agree.
    inked_rows = int((mask.sum(axis=1) > 0).sum())
    row_score = clamp(inked_rows / max(1.0, 0.15 * img_h), 0.0, 1.0)
    agreement = band_agreement(mask, bounds[0], bounds[1])
    measurement.confidence = round(row_score * (0.6 + 0.4 * agreement), 3)

    measurement.content = (content_x0, content_x1)
    measurement.source = "+".join(sources)

    content_width_percent = 100.0 * (content_x1 - content_x0) / width_pt
    if content_width_percent < cfg.min_content_width_percent:
        measurement.reason = (
            f"content only {content_width_percent:.0f}% of page width "
            f"(< {cfg.min_content_width_percent:.0f}%)"
        )
    elif measurement.confidence < cfg.min_confidence:
        measurement.reason = (
            f"low detection confidence {measurement.confidence:.2f} "
            f"(< {cfg.min_confidence:.2f})"
        )
    return measurement


# --------------------------------------------------------------------------------------
# Deciding the crop
# --------------------------------------------------------------------------------------


def group_key(index: int, cfg: CropConfig) -> str:
    """Group name for a 0-based page index."""
    if cfg.group != "odd-even":
        return "all"
    return "odd" if (index + 1) % 2 == 1 else "even"


def aggregate_bounds(
    measurements: Sequence[PageMeasurement], cfg: CropConfig
) -> Dict[str, Tuple[float, float]]:
    """Pick one conservative (left, right) blank margin per group, in points.

    Uses a low percentile of the measured blank margins — effectively the narrowest margin in
    the group — so that a handful of unusually wide pages cannot push the crop into any other
    page's content, while genuine outliers do not veto cropping the whole book.

    Margins are pooled as absolute lengths rather than as a share of the page width. A share
    only means the same thing while every page is the same width, and pages stop being the
    same width as soon as some of them carry a scanner border — or as soon as the tool is run
    a second time on its own output. Pooling shares in that state leaves a little more to trim
    on the wider pages every run, so the document never settles.
    """
    usable = [m for m in measurements if m.usable]
    if not usable:
        return {}

    buckets: Dict[str, List[PageMeasurement]] = {}
    for m in usable:
        buckets.setdefault(group_key(m.index, cfg), []).append(m)

    # A group with too little evidence borrows the document-wide figure instead.
    combined_left = float(np.percentile([m.left_margin_pt for m in usable], cfg.outlier_percentile))
    combined_right = float(np.percentile([m.right_margin_pt for m in usable], cfg.outlier_percentile))

    bounds: Dict[str, Tuple[float, float]] = {}
    for name, group in buckets.items():
        if len(group) < 3:
            bounds[name] = (combined_left, combined_right)
            continue
        left = float(np.percentile([m.left_margin_pt for m in group], cfg.outlier_percentile))
        right = float(np.percentile([m.right_margin_pt for m in group], cfg.outlier_percentile))
        bounds[name] = (left, right)
    return bounds


def decide_crop(
    measurement: PageMeasurement,
    cfg: CropConfig,
    uniform_bounds: Optional[Dict[str, Tuple[float, float]]],
) -> Tuple[Optional[Tuple[float, float]], str]:
    """Return the crop window ``(x0, x1)`` in displayed points, or ``None`` with a reason."""
    width = measurement.width_pt
    if width <= 0:
        return None, "degenerate page size"

    # A page we could not measure confidently is left alone in either mode.  Applying a
    # figure derived from its neighbours would crop it with nothing verifying that its own
    # content survives — exactly the case where content gets cut.
    if not measurement.usable or measurement.content is None:
        return None, measurement.reason or "no content detected"

    if uniform_bounds is not None:
        key = group_key(measurement.index, cfg)
        if key not in uniform_bounds:
            return None, "no usable measurement for this group"
        left_margin, right_margin = uniform_bounds[key]
        # Never cut into what *this* page actually shows.
        content_x0 = min(left_margin, measurement.content[0])
        content_x1 = max(width - right_margin, measurement.content[1])
    else:
        content_x0, content_x1 = measurement.content

    x0 = content_x0 - cfg.safety_pt
    x1 = content_x1 + cfg.safety_pt

    # Keep the window on the sheet.  Without this the safety margin — or a group-wide
    # figure driven by some other page — can reach past the paper edge and leave a strip of
    # dark scanner background at the side.  The detected content always wins over the sheet
    # edge, so this can only ever discard background, never printing.
    if measurement.paper is not None:
        paper_x0, paper_x1 = measurement.paper
        x0 = max(x0, min(paper_x0, content_x0))
        x1 = min(x1, max(paper_x1, content_x1))

    # Hard cap on how much of the width may disappear from either side.
    cap = width * cfg.max_crop_percent / 100.0
    if x0 > cap or x1 < width - cap:
        # Worth saying out loud: the page had more margin than the cap allows, so the cap —
        # not the content — is deciding the crop, and raising it would gain real width.
        measurement.capped = True
    x0 = clamp(x0, 0.0, cap)
    x1 = clamp(x1, width - cap, width)

    if x1 - x0 < 1.0:
        return None, "crop window collapsed"

    removed = (x0 + (width - x1)) / width * 100.0
    if removed < cfg.min_gain_percent:
        return None, f"gain {removed:.1f}% below --min-gain-percent"
    return (x0, x1), ""


# --------------------------------------------------------------------------------------
# Applying the crop
# --------------------------------------------------------------------------------------


def displayed_to_cropbox(page, x0: float, x1: float):
    """Convert a displayed-space x-range into a CropBox rectangle.

    ``set_cropbox`` expects unrotated coordinates relative to the MediaBox, whereas the
    measurement happened in the rotated, crop-box-relative frame the reader sees.  The
    de-rotation matrix plus the crop-box offset bridge the two; this holds for /Rotate
    0, 90, 180 and 270 alike, which is why a landscape-rotated page loses its true left and
    right sides rather than its top and bottom.
    """
    displayed = fitz.Rect(x0, 0.0, x1, page.rect.height)
    unrotated = displayed * page.derotation_matrix
    unrotated.normalize()
    offset = page.cropbox_position
    target = unrotated + fitz.Rect(offset.x, offset.y, offset.x, offset.y)

    # Guard against floating-point drift pushing the box a hair outside the MediaBox.
    media = page.mediabox
    target.x0 = clamp(target.x0, media.x0, media.x1)
    target.x1 = clamp(target.x1, media.x0, media.x1)
    target.y0 = clamp(target.y0, media.y0, media.y1)
    target.y1 = clamp(target.y1, media.y0, media.y1)
    target.normalize()
    return target


def apply_crop(page, x0: float, x1: float) -> PageResult:
    """Narrow one page's CropBox.  Never rewrites content, never touches top/bottom."""
    old_width = page.rect.width
    result = PageResult(index=page.number, cropped=False, old_width_pt=old_width, new_width_pt=old_width)
    try:
        target = displayed_to_cropbox(page, x0, x1)
        if target.is_empty or target.width < 1.0 or target.height < 1.0:
            result.reason = "computed crop box is empty"
            return result
        page.set_cropbox(target)
    except Exception as exc:  # a malformed page must not abort the document
        result.reason = f"could not set crop box ({exc})"
        return result

    result.cropped = True
    result.new_width_pt = page.rect.width
    result.removed_left_pt = x0
    result.removed_right_pt = old_width - x1
    return result


# --------------------------------------------------------------------------------------
# Preview
# --------------------------------------------------------------------------------------

_CAPTION_STRIP_PX = 46


def _annotate_page(page, measurement: PageMeasurement, crop, reason: str, cfg: CropConfig):
    """Render a page with the detected boxes and the proposed crop drawn on top."""
    pix = page.get_pixmap(dpi=cfg.preview_dpi, alpha=False)
    buf = np.frombuffer(pix.samples, dtype=np.uint8)
    rgb = buf.reshape(pix.height, pix.stride)[:, : pix.width * pix.n].reshape(
        pix.height, pix.width, pix.n
    )
    canvas = cv2.cvtColor(np.ascontiguousarray(rgb), cv2.COLOR_RGB2BGR)
    height, width = canvas.shape[:2]
    zoom = width / page.rect.width if page.rect.width else 1.0

    def to_px(value: float) -> int:
        return int(round(clamp(value * zoom, 0, width - 1)))

    # Shade the regions that would be removed.
    if crop is not None:
        shade = canvas.copy()
        left_px, right_px = to_px(crop[0]), to_px(crop[1])
        cv2.rectangle(shade, (0, 0), (left_px, height), (60, 60, 60), -1)
        cv2.rectangle(shade, (right_px, 0), (width, height), (60, 60, 60), -1)
        canvas = cv2.addWeighted(shade, 0.35, canvas, 0.65, 0)

    if measurement.paper is not None:  # blue: detected sheet edges
        for value in measurement.paper:
            cv2.line(canvas, (to_px(value), 0), (to_px(value), height), (200, 80, 0), 2)
    if measurement.content is not None:  # red: detected content edges
        for value in measurement.content:
            cv2.line(canvas, (to_px(value), 0), (to_px(value), height), (0, 0, 220), 2)
    if crop is not None:  # green: the proposed crop
        for value in crop:
            cv2.line(canvas, (to_px(value), 0), (to_px(value), height), (0, 170, 0), 3)

    strip = np.full((_CAPTION_STRIP_PX, width, 3), 255, np.uint8)
    if crop is not None:
        headline = (
            f"page {measurement.index + 1}  |  crop -{pt_to_mm(crop[0]):.1f}mm left, "
            f"-{pt_to_mm(measurement.width_pt - crop[1]):.1f}mm right  "
            f"({100.0 * (crop[0] + measurement.width_pt - crop[1]) / measurement.width_pt:.1f}% of width)"
        )
        colour = (0, 120, 0)
    else:
        headline = f"page {measurement.index + 1}  |  SKIPPED: {reason or 'no crop'}"
        colour = (0, 0, 190)
    detail = (
        f"confidence {measurement.confidence:.2f}  skew {measurement.skew_deg:+.2f}deg  "
        f"source {measurement.source or 'n/a'}   "
        "[blue=sheet  red=content  green=crop]"
    )
    cv2.putText(strip, headline, (8, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.45, colour, 1, cv2.LINE_AA)
    cv2.putText(strip, detail, (8, 38), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (90, 90, 90), 1, cv2.LINE_AA)
    return np.vstack([strip, canvas])


def pick_preview_pages(indices: Sequence[int], count: int) -> List[int]:
    """Evenly spaced sample across the pages under consideration, ends included."""
    if not indices:
        return []
    count = max(1, min(count, len(indices)))
    if count == 1:
        return [indices[0]]
    positions = np.linspace(0, len(indices) - 1, count).round().astype(int)
    return sorted({indices[p] for p in positions})


def write_preview(
    doc,
    measurements: Dict[int, PageMeasurement],
    decisions: Dict[int, Tuple[Optional[Tuple[float, float]], str]],
    sample: Sequence[int],
    output: Path,
    cfg: CropConfig,
) -> Optional[Path]:
    """Write an annotated sample PDF (and optional PNGs) showing the proposed boundaries."""
    if not sample:
        return None
    preview_doc = fitz.open()
    png_dir = output.with_name(output.stem + "_preview_png")
    if cfg.preview_png:
        png_dir.mkdir(parents=True, exist_ok=True)

    progress = Progress(len(sample), "Rendering preview", cfg.quiet)
    try:
        for index in sample:
            page = doc[index]
            measurement = measurements.get(
                index, PageMeasurement(index, page.rect.width, page.rect.height)
            )
            crop, reason = decisions.get(index, (None, "not measured"))
            image = _annotate_page(page, measurement, crop, reason, cfg)
            ok, encoded = cv2.imencode(".png", image)
            if not ok:
                continue
            data = encoded.tobytes()
            if cfg.preview_png:
                (png_dir / f"page_{index + 1:04d}.png").write_bytes(data)
            scale = 72.0 / cfg.preview_dpi
            width_pt = image.shape[1] * scale
            height_pt = image.shape[0] * scale
            new_page = preview_doc.new_page(width=width_pt, height=height_pt)
            new_page.insert_image(fitz.Rect(0, 0, width_pt, height_pt), stream=data)
            progress.advance()
    finally:
        progress.close()

    preview_path = output.with_name(output.stem + "_preview.pdf")
    preview_doc.save(preview_path, garbage=3, deflate=True)
    preview_doc.close()
    if cfg.preview_png and not cfg.quiet:
        print(f"Preview images written to {png_dir}")
    return preview_path


# --------------------------------------------------------------------------------------
# Optional deskew rendering (the only lossy path)
# --------------------------------------------------------------------------------------


def render_deskewed_page(out_doc, page, angle: float, crop, cfg: CropConfig) -> bool:
    """Replace a tilted page with a straightened raster of itself.

    This is the one operation that re-encodes page content, which is why it lives behind
    ``--deskew-render`` and is off by default.  The page is rasterised at ``--render-dpi``,
    rotated with cubic interpolation onto a white canvas and re-inserted at its original
    physical size, so the page keeps its dimensions and is never stretched.
    """
    try:
        pix = page.get_pixmap(dpi=cfg.render_dpi, alpha=False)
        buf = np.frombuffer(pix.samples, dtype=np.uint8)
        rgb = buf.reshape(pix.height, pix.stride)[:, : pix.width * pix.n].reshape(
            pix.height, pix.width, pix.n
        )
        image = cv2.cvtColor(np.ascontiguousarray(rgb), cv2.COLOR_RGB2BGR)
        straight = _rotate(image, angle, border_value=255)

        zoom = pix.width / page.rect.width
        x0 = int(round(clamp(crop[0] * zoom, 0, pix.width - 1))) if crop else 0
        x1 = int(round(clamp(crop[1] * zoom, 1, pix.width))) if crop else pix.width
        if x1 - x0 < 2:
            return False
        cropped = straight[:, x0:x1]

        ok, encoded = cv2.imencode(".png", cropped)
        if not ok:
            return False
        width_pt = (x1 - x0) / zoom
        height_pt = page.rect.height
        new_page = out_doc.new_page(width=width_pt, height=height_pt)
        new_page.insert_image(fitz.Rect(0, 0, width_pt, height_pt), stream=encoded.tobytes())
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------------------


def open_document(path: Path):
    """Open a PDF with clear errors for the usual failure modes."""
    if not path.exists():
        raise CropperError(f"Input file not found: {path}")
    if not path.is_file():
        raise CropperError(f"Input path is not a file: {path}")
    try:
        doc = fitz.open(path)
    except Exception as exc:
        raise CropperError(f"Could not open {path.name} as a PDF: {exc}") from exc
    if doc.needs_pass:
        doc.close()
        raise CropperError(
            f"{path.name} is password-protected. Remove the password first, then re-run."
        )
    if doc.page_count == 0:
        doc.close()
        raise CropperError(f"{path.name} contains no pages.")
    return doc


def parse_page_ranges(spec: str, page_count: int) -> Set[int]:
    """Parse ``"1-10,15,20-"`` into a set of 0-based page indices."""
    selected: Set[int] = set()
    for chunk in spec.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            if "-" in chunk:
                start_text, _, end_text = chunk.partition("-")
                start = int(start_text) if start_text.strip() else 1
                end = int(end_text) if end_text.strip() else page_count
            else:
                start = end = int(chunk)
        except ValueError as exc:
            raise CropperError(f"Could not understand page range {chunk!r}.") from exc
        if start < 1 or end < start:
            raise CropperError(f"Invalid page range {chunk!r}.")
        selected.update(range(start - 1, min(end, page_count)))
    if not selected:
        raise CropperError("The --pages selection matched no pages.")
    return selected


def measure_document(doc, indices: Sequence[int], cfg: CropConfig) -> Dict[int, PageMeasurement]:
    """Measure every selected page, tolerating per-page failures."""
    measurements: Dict[int, PageMeasurement] = {}
    progress = Progress(len(indices), "Analysing pages ", cfg.quiet)
    try:
        for index in indices:
            try:
                measurements[index] = measure_page(doc[index], cfg)
            except Exception as exc:
                page = doc[index]
                measurements[index] = PageMeasurement(
                    index=index,
                    width_pt=page.rect.width,
                    height_pt=page.rect.height,
                    reason=f"analysis failed ({exc})",
                )
            progress.advance()
    finally:
        progress.close()
    return measurements


def process_pdf(input_path: Path, output_path: Path, cfg: CropConfig) -> RunSummary:
    """Measure, decide and write.  The input file is opened read-only and never modified."""
    _require_dependencies()
    started = time.perf_counter()
    summary = RunSummary(input_path=input_path, output_path=output_path)

    doc = open_document(input_path)
    try:
        page_count = doc.page_count
        indices = sorted(cfg.pages) if cfg.pages else list(range(page_count))
        indices = [i for i in indices if 0 <= i < page_count]
        if not indices:
            raise CropperError("No pages selected for processing.")

        measurements = measure_document(doc, indices, cfg)
        summary.measurements = [measurements[i] for i in indices]

        uniform_bounds: Optional[Dict[str, Tuple[float, float]]] = None
        if cfg.mode == "uniform":
            uniform_bounds = aggregate_bounds(summary.measurements, cfg)
            summary.uniform_bounds = uniform_bounds
            if not uniform_bounds:
                if not cfg.quiet:
                    print(
                        "No page produced a confident measurement — nothing will be cropped.",
                        file=sys.stderr,
                    )

        decisions: Dict[int, Tuple[Optional[Tuple[float, float]], str]] = {}
        for index in indices:
            decisions[index] = decide_crop(measurements[index], cfg, uniform_bounds)

        if cfg.preview:
            sample = pick_preview_pages(indices, cfg.preview_pages)
            preview_path = write_preview(doc, measurements, decisions, sample, output_path, cfg)
            summary.output_path = preview_path
            summary.elapsed_s = time.perf_counter() - started
            summary.results = [
                PageResult(
                    index=i,
                    cropped=decisions[i][0] is not None,
                    reason=decisions[i][1],
                    old_width_pt=measurements[i].width_pt,
                    new_width_pt=(
                        decisions[i][0][1] - decisions[i][0][0]
                        if decisions[i][0]
                        else measurements[i].width_pt
                    ),
                    removed_left_pt=decisions[i][0][0] if decisions[i][0] else 0.0,
                    removed_right_pt=(
                        measurements[i].width_pt - decisions[i][0][1] if decisions[i][0] else 0.0
                    ),
                )
                for i in indices
            ]
            return summary

        if cfg.deskew_render:
            summary.results = _write_with_deskew(
                doc, indices, measurements, decisions, uniform_bounds, output_path, cfg
            )
        else:
            summary.results = _write_cropbox_only(doc, indices, decisions, output_path, cfg)
    finally:
        doc.close()

    summary.elapsed_s = time.perf_counter() - started
    return summary


def _save(doc, output_path: Path) -> None:
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        doc.save(output_path, garbage=3, deflate=True)
    except Exception as exc:
        raise CropperError(f"Could not write {output_path}: {exc}") from exc


def _write_cropbox_only(
    doc,
    indices: Sequence[int],
    decisions: Dict[int, Tuple[Optional[Tuple[float, float]], str]],
    output_path: Path,
    cfg: CropConfig,
) -> List[PageResult]:
    """Default path: adjust crop boxes in memory and save to a new file. Fully lossless."""
    results: List[PageResult] = []
    progress = Progress(len(indices), "Cropping pages  ", cfg.quiet)
    try:
        for index in indices:
            page = doc[index]
            crop, reason = decisions[index]
            if crop is None:
                results.append(
                    PageResult(
                        index=index,
                        cropped=False,
                        reason=reason or "skipped",
                        old_width_pt=page.rect.width,
                        new_width_pt=page.rect.width,
                    )
                )
            else:
                results.append(apply_crop(page, crop[0], crop[1]))
            progress.advance()
    finally:
        progress.close()
    _save(doc, output_path)
    return results


def _write_with_deskew(
    doc,
    indices: Sequence[int],
    measurements: Dict[int, PageMeasurement],
    decisions: Dict[int, Tuple[Optional[Tuple[float, float]], str]],
    uniform_bounds: Optional[Dict[str, Tuple[float, float]]],
    output_path: Path,
    cfg: CropConfig,
) -> List[PageResult]:
    """--deskew-render path: straighten tilted pages, pass everything else through losslessly."""
    results: List[PageResult] = []
    selected = set(indices)
    out_doc = fitz.open()
    progress = Progress(doc.page_count, "Cropping pages  ", cfg.quiet)
    try:
        for index in range(doc.page_count):
            page = doc[index]
            crop, reason = decisions.get(index, (None, "not selected"))
            angle = measurements[index].skew_deg if index in measurements else 0.0
            needs_deskew = index in selected and abs(angle) >= cfg.deskew_min_angle

            if needs_deskew:
                # The page is about to be straightened, so the crop has to be recomputed in
                # the straightened frame rather than the tilted one the decision used.
                straight_crop, straight_reason = decide_crop(
                    measurements[index].straightened(), cfg, uniform_bounds
                )
                if render_deskewed_page(out_doc, page, angle, straight_crop, cfg):
                    results.append(
                        PageResult(
                            index=index,
                            cropped=straight_crop is not None,
                            reason=straight_reason if straight_crop is None else "",
                            old_width_pt=page.rect.width,
                            new_width_pt=out_doc[-1].rect.width,
                            removed_left_pt=straight_crop[0] if straight_crop else 0.0,
                            removed_right_pt=(
                                page.rect.width - straight_crop[1] if straight_crop else 0.0
                            ),
                            deskewed=True,
                        )
                    )
                    progress.advance()
                    continue
                # Straightening failed; fall through and crop the page as it is.

            out_doc.insert_pdf(doc, from_page=index, to_page=index)
            new_page = out_doc[-1]
            if crop is None:
                results.append(
                    PageResult(
                        index=index,
                        cropped=False,
                        reason=reason or "skipped",
                        old_width_pt=page.rect.width,
                        new_width_pt=page.rect.width,
                    )
                )
            else:
                result = apply_crop(new_page, crop[0], crop[1])
                result.index = index
                results.append(result)
            progress.advance()
    finally:
        progress.close()
    _save(out_doc, output_path)
    out_doc.close()
    return results


# --------------------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------------------


def print_measurement_table(summary: RunSummary) -> None:
    print("\nPer-page measurements")
    print(f"  {'page':>5}  {'width':>8}  {'content':>17}  {'conf':>5}  {'skew':>6}  source")
    for m in summary.measurements:
        content = f"{m.content[0]:7.1f}-{m.content[1]:7.1f}" if m.content else " " * 17
        note = f"  <- {m.reason}" if m.reason else ""
        print(
            f"  {m.index + 1:>5}  {m.width_pt:8.1f}  {content}  {m.confidence:5.2f}  "
            f"{m.skew_deg:+6.2f}  {m.source or '-'}{note}"
        )


def print_summary(summary: RunSummary, cfg: CropConfig) -> None:
    results = summary.results
    total = len(results)
    cropped = [r for r in results if r.cropped]
    skipped = [r for r in results if not r.cropped]

    print("\n" + "=" * 68)
    print("SUMMARY")
    print("=" * 68)
    print(f"  Input                 : {summary.input_path}")
    print(f"  Output                : {summary.output_path}")
    print(f"  Mode                  : {cfg.mode}" + (f" ({cfg.group})" if cfg.mode == "uniform" else ""))
    print(f"  Safety margin         : {cfg.safety_margin_mm:.1f} mm per side")
    print(f"  Pages examined        : {total}")
    print(f"  Pages cropped         : {len(cropped)}")
    print(f"  Pages left untouched  : {len(skipped)}")

    if summary.uniform_bounds:
        print("  Margin found          :")
        for name, (left, right) in sorted(summary.uniform_bounds.items()):
            print(f"      {name:<5} left {pt_to_mm(left):5.1f} mm, right {pt_to_mm(right):5.1f} mm")

    if cropped:
        reductions = [r.reduction_percent for r in cropped]
        left_mm = [pt_to_mm(r.removed_left_pt) for r in cropped]
        right_mm = [pt_to_mm(r.removed_right_pt) for r in cropped]
        print(
            f"  Width reduction       : avg {statistics.fmean(reductions):.1f}%, "
            f"max {max(reductions):.1f}%"
        )
        print(
            f"  Removed per side      : left avg {statistics.fmean(left_mm):.1f} mm, "
            f"right avg {statistics.fmean(right_mm):.1f} mm"
        )
        deskewed = sum(1 for r in cropped if r.deskewed)
        if deskewed:
            print(f"  Pages straightened    : {deskewed} (re-rendered at {cfg.render_dpi} dpi)")

    capped = sum(1 for m in summary.measurements if m.capped)
    if capped:
        print(
            f"\n  Note: {capped} page(s) had more margin than --max-crop-percent "
            f"({cfg.max_crop_percent:.0f}%) allows,\n"
            f"  so the cap decided the crop rather than the content. Raising it would "
            f"recover more width."
        )

    if skipped:
        reasons: Dict[str, int] = {}
        for r in skipped:
            key = r.reason or "skipped"
            # Collapse numeric variants so the summary stays short.
            if key.startswith("content only"):
                key = "content too narrow to trust"
            elif key.startswith("low detection confidence"):
                key = "low detection confidence"
            elif key.startswith("gain"):
                key = "not enough margin to be worth cropping"
            reasons[key] = reasons.get(key, 0) + 1
        print("  Reasons pages were left untouched:")
        for reason, count in sorted(reasons.items(), key=lambda kv: -kv[1]):
            print(f"      {count:>4}  {reason}")

    if summary.output_path and summary.output_path.exists() and summary.input_path:
        in_mb = summary.input_path.stat().st_size / 1_048_576
        out_mb = summary.output_path.stat().st_size / 1_048_576
        print(f"  File size             : {in_mb:.2f} MB -> {out_mb:.2f} MB")
    print(f"  Elapsed               : {summary.elapsed_s:.1f} s")
    print("=" * 68)
    if cfg.preview:
        print("Preview only — no cropped PDF was written.")
        print("Re-run without --preview once the green crop lines look right.")
    print()


# --------------------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pdf_margin_cropper.py",
        description=(
            "Trim unnecessary left/right margins from a scanned PDF so pages fill more of a "
            "phone screen. Top and bottom margins, headers, footers, page numbers and "
            "footnotes are preserved, and the original file is never modified."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python pdf_margin_cropper.py book.pdf --preview\n"
            "  python pdf_margin_cropper.py book.pdf\n"
            '  python pdf_margin_cropper.py "C:\\Users\\me\\Books\\book.pdf" '
            "--safety-margin-mm 6 --mode per-page\n"
        ),
    )
    parser.add_argument("input", type=Path, help="the scanned PDF to read")
    parser.add_argument(
        "-o", "--output", type=Path, default=None,
        help="output PDF (default: <input>_cropped.pdf; the input is never overwritten)",
    )
    parser.add_argument("--force", action="store_true", help="overwrite the output file if it exists")

    crop = parser.add_argument_group("cropping")
    crop.add_argument("--mode", choices=("uniform", "per-page"), default="uniform",
                      help="one crop for the whole document, or one crop per page")
    crop.add_argument("--group", choices=("odd-even", "all"), default="odd-even",
                      help="in uniform mode, whether odd and even pages get their own crop")
    crop.add_argument("--safety-margin-mm", type=float, default=4.0,
                      help="blank space kept outside the detected content, per side")
    crop.add_argument("--max-crop-percent", type=float, default=18.0,
                      help="hard cap on how much of the width may be removed from each side")
    crop.add_argument("--min-gain-percent", type=float, default=1.0,
                      help="skip a page when the crop would gain less than this")

    detect = parser.add_argument_group("detection")
    detect.add_argument("--dpi", type=int, default=150,
                        help="resolution used for analysis only; never affects output quality")
    detect.add_argument("--ink-threshold", type=float, default=0.82,
                        help="a pixel counts as ink below this fraction of local paper brightness")
    detect.add_argument("--min-content-width-percent", type=float, default=35.0,
                        help="skip a page whose detected content is narrower than this")
    detect.add_argument("--min-confidence", type=float, default=0.55,
                        help="skip a page whose detection confidence falls below this (0-1)")
    detect.add_argument("--outlier-percentile", type=float, default=2.0,
                        help="percentile of measured margins used for the uniform crop")
    detect.add_argument("--ignore-text-layer", action="store_true",
                        help="use pixel analysis only, ignoring any OCR text layer")

    deskew = parser.add_argument_group("deskew (off by default)")
    deskew.add_argument("--deskew", action="store_true",
                        help="straighten pages before measuring, for accurate margins on tilted scans")
    deskew.add_argument("--deskew-render", action="store_true",
                        help="also physically straighten tilted pages; this re-renders them (lossy)")
    deskew.add_argument("--max-skew-deg", type=float, default=5.0, help="largest tilt to correct")
    deskew.add_argument("--render-dpi", type=int, default=300,
                        help="resolution used when --deskew-render re-renders a page")

    preview = parser.add_argument_group("preview")
    preview.add_argument("--preview", action="store_true",
                         help="export annotated sample pages and exit without writing the PDF")
    preview.add_argument("--preview-pages", type=int, default=6, help="how many samples to export")
    preview.add_argument("--preview-dpi", type=int, default=120, help="resolution of the samples")
    preview.add_argument("--preview-png", action="store_true", help="also write the samples as PNGs")

    misc = parser.add_argument_group("other")
    misc.add_argument("--pages", default=None, metavar="RANGES",
                      help='limit processing to e.g. "1-20,45"; other pages are copied unchanged')
    misc.add_argument("-v", "--verbose", action="store_true", help="print the per-page measurements")
    misc.add_argument("-q", "--quiet", action="store_true", help="suppress progress output")
    return parser


def config_from_args(args: argparse.Namespace, page_count: int) -> CropConfig:
    return CropConfig(
        mode=args.mode,
        group=args.group,
        safety_margin_mm=args.safety_margin_mm,
        max_crop_percent=args.max_crop_percent,
        min_gain_percent=args.min_gain_percent,
        dpi=args.dpi,
        ink_threshold=args.ink_threshold,
        min_content_width_percent=args.min_content_width_percent,
        min_confidence=args.min_confidence,
        use_text_layer=not args.ignore_text_layer,
        outlier_percentile=args.outlier_percentile,
        deskew=args.deskew or args.deskew_render,
        deskew_render=args.deskew_render,
        max_skew_deg=args.max_skew_deg,
        render_dpi=args.render_dpi,
        preview=args.preview,
        preview_pages=args.preview_pages,
        preview_dpi=args.preview_dpi,
        preview_png=args.preview_png,
        pages=parse_page_ranges(args.pages, page_count) if args.pages else None,
        verbose=args.verbose,
        quiet=args.quiet,
    )


def validate_args(args: argparse.Namespace) -> None:
    if args.safety_margin_mm < 0:
        raise CropperError("--safety-margin-mm cannot be negative.")
    if not 0 <= args.max_crop_percent < 50:
        raise CropperError("--max-crop-percent must be between 0 and 50.")
    if args.dpi < 50 or args.dpi > 600:
        raise CropperError("--dpi should be between 50 and 600.")
    if not 0.0 < args.ink_threshold < 1.0:
        raise CropperError("--ink-threshold must be between 0 and 1.")
    if not 0.0 <= args.min_confidence <= 1.0:
        raise CropperError("--min-confidence must be between 0 and 1.")
    if not 0.0 <= args.outlier_percentile <= 50.0:
        raise CropperError("--outlier-percentile must be between 0 and 50.")
    if args.preview_pages < 1:
        raise CropperError("--preview-pages must be at least 1.")


def resolve_output(args: argparse.Namespace) -> Path:
    input_path = args.input.expanduser()
    output_path = (
        args.output.expanduser() if args.output else input_path.with_name(input_path.stem + "_cropped.pdf")
    )
    try:
        same = output_path.resolve() == input_path.resolve()
    except OSError:
        same = os.path.abspath(output_path) == os.path.abspath(input_path)
    if same:
        raise CropperError("The output path must differ from the input — the original is never modified.")
    if output_path.exists() and not args.force and not args.preview:
        raise CropperError(f"{output_path} already exists. Use --force to overwrite it.")
    return output_path


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        _require_dependencies()
        validate_args(args)
        input_path = args.input.expanduser()
        output_path = resolve_output(args)

        doc = open_document(input_path)
        page_count = doc.page_count
        doc.close()

        cfg = config_from_args(args, page_count)
        summary = process_pdf(input_path, output_path, cfg)

        if cfg.verbose:
            print_measurement_table(summary)
        if not cfg.quiet:
            print_summary(summary, cfg)
        return 0
    except CropperError as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nInterrupted — no output was written.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
