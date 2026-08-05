#!/usr/bin/env python3
"""Run the cropper across every mode and input shape, and check nothing was lost.

Builds the synthetic scanned book, derives a few awkward variants from it, then for each run
calls verify_crop.py to confirm the output is an exact sub-region of the input with no content
cut. Also checks the invariants that make the tool safe to point at someone's library: the
input file is never written to, the embedded scans come through byte for byte, running it
twice changes nothing, and handled errors exit cleanly.

Usage:
    python tools/run_tests.py
    python tools/run_tests.py --real-page real_page.pdf     # add a page of your own
    python tools/run_tests.py --keep                        # leave the work directory behind
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

import fitz

HERE = Path(__file__).resolve().parent
CROPPER = HERE.parent / "pdf_margin_cropper.py"
MAKE_SAMPLE = HERE / "make_sample_pdf.py"
VERIFY = HERE / "verify_crop.py"

# Flag combinations that must all leave the content intact.
MODES: Tuple[Tuple[str, List[str]], ...] = (
    ("defaults", []),
    ("per-page", ["--mode", "per-page"]),
    ("group all", ["--group", "all"]),
    ("deskew", ["--deskew"]),
    ("per-page + deskew", ["--mode", "per-page", "--deskew"]),
    ("safety 0mm", ["--safety-margin-mm", "0"]),
    ("safety 8mm", ["--safety-margin-mm", "8"]),
    ("max-crop 5%", ["--max-crop-percent", "5"]),
    ("min-confidence 0.9", ["--min-confidence", "0.9"]),
    ("ignore text layer", ["--ignore-text-layer"]),
    ("outlier pct 10", ["--outlier-percentile", "10"]),
    ("dpi 100", ["--dpi", "100"]),
    ("dpi 250", ["--dpi", "250"]),
    ("ink threshold 0.9", ["--ink-threshold", "0.9"]),
    ("page subset", ["--pages", "2-6"]),
)


class Report:
    def __init__(self) -> None:
        self.passed = 0
        self.failed: List[str] = []

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        if ok:
            self.passed += 1
            print(f"  PASS  {name}")
        else:
            self.failed.append(name)
            print(f"  FAIL  {name}{(' -> ' + detail) if detail else ''}")


def run(cmd: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *cmd], capture_output=True, text=True)


def crop(source: Path, output: Path, extra: Optional[List[str]] = None) -> subprocess.CompletedProcess:
    return run([str(CROPPER), str(source), "-o", str(output), "--force", "-q", *(extra or [])])


def verify(source: Path, output: Path) -> Tuple[bool, str]:
    result = run([str(VERIFY), str(source), str(output), "-q"])
    return result.returncode == 0, (result.stdout + result.stderr).strip().splitlines()[-1:][0] if (
        result.stdout or result.stderr
    ) else ""


def make_variants(work: Path, sample: Path) -> List[Tuple[str, Path]]:
    """Derive the awkward input shapes the cropper has to cope with."""
    variants: List[Tuple[str, Path]] = []

    rotated = work / "rot90.pdf"
    doc = fitz.open(sample)
    for page in doc:
        page.set_rotation(90)
    doc.save(rotated)
    doc.close()
    variants.append(("rotated /Rotate 90", rotated))

    precropped = work / "precropped.pdf"
    doc = fitz.open(sample)
    for page in doc:
        box = page.mediabox
        page.set_cropbox(fitz.Rect(box.x0 + 18, box.y0 + 12, box.x1 - 18, box.y1 - 12))
    doc.save(precropped)
    doc.close()
    variants.append(("already-cropped CropBox", precropped))

    digital = work / "digital.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    for index, y in enumerate(range(120, 720, 22)):
        page.insert_text((150, y), f"digital text line {index} with several words on it", fontsize=11)
    page.insert_text((280, 790), "7", fontsize=10)
    page.insert_text((120, 760), "a footnote set wider than the body", fontsize=8)
    doc.save(digital)
    doc.close()
    variants.append(("digital PDF with text layer", digital))

    return variants


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="run_tests.py", description="Exercise the cropper across every mode and input shape."
    )
    parser.add_argument("--real-page", type=Path, default=None,
                        help="an extra PDF to test, e.g. one built by page_from_screenshot.py")
    parser.add_argument("--keep", action="store_true", help="keep the temporary work directory")
    args = parser.parse_args(argv)

    for required in (CROPPER, MAKE_SAMPLE, VERIFY):
        if not required.exists():
            print(f"Error: missing {required}", file=sys.stderr)
            return 2
    if args.real_page and not args.real_page.exists():
        print(f"Error: --real-page not found: {args.real_page}", file=sys.stderr)
        return 2

    work = Path(tempfile.mkdtemp(prefix="pdfcrop-tests-"))
    report = Report()
    try:
        sample = work / "sample.pdf"
        built = run([str(MAKE_SAMPLE), str(sample)])
        if built.returncode != 0 or not sample.exists():
            print(f"Error: could not build the fixture:\n{built.stderr}", file=sys.stderr)
            return 2
        print(f"Fixture: {sample.name} ({fitz.open(sample).page_count} pages)\n")

        print("== content safety across modes ==")
        for name, flags in MODES:
            output = work / "out.pdf"
            result = crop(sample, output, flags)
            if result.returncode != 0:
                report.check(name, False, result.stderr.strip().splitlines()[-1:] or "crop failed")
                continue
            ok, detail = verify(sample, output)
            report.check(name, ok, detail)

        print("\n== content safety across input shapes ==")
        targets = make_variants(work, sample)
        if args.real_page:
            targets.append((f"real page ({args.real_page.name})", args.real_page))
        for name, source in targets:
            output = work / "out2.pdf"
            result = crop(source, output)
            if result.returncode != 0:
                report.check(name, False, "crop failed")
                continue
            ok, detail = verify(source, output)
            report.check(name, ok, detail)

        print("\n== invariants ==")
        baseline = work / "baseline.pdf"
        shutil.copy(sample, baseline)
        before = hashlib.sha256(baseline.read_bytes()).hexdigest()
        cropped = work / "cropped.pdf"
        crop(baseline, cropped)
        after = hashlib.sha256(baseline.read_bytes()).hexdigest()
        report.check("input file never written to", before == after)

        src, out = fitz.open(sample), fitz.open(cropped)
        report.check("page count preserved", src.page_count == out.page_count)
        report.check(
            "page heights preserved",
            all(abs(src[i].rect.height - out[i].rect.height) < 0.01 for i in range(src.page_count)),
        )
        identical = True
        for index in range(src.page_count):
            for a, b in zip(src[index].get_images(True), out[index].get_images(True)):
                if src.extract_image(a[0])["image"] != out.extract_image(b[0])["image"]:
                    identical = False
        report.check("embedded scans byte-identical", identical)
        src.close()
        out.close()

        twice = work / "twice.pdf"
        crop(cropped, twice)
        first, second = fitz.open(cropped), fitz.open(twice)
        report.check(
            "re-running changes nothing further",
            all(abs(first[i].rect.width - second[i].rect.width) < 0.5 for i in range(first.page_count)),
        )
        first.close()
        second.close()

        print("\n== error handling ==")
        report.check("missing input exits 2",
                     crop(work / "nope.pdf", work / "x.pdf").returncode == 2)
        report.check("output equal to input exits 2",
                     crop(sample, sample).returncode == 2)
        encrypted = work / "encrypted.pdf"
        doc = fitz.open(sample)
        doc.save(encrypted, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="x")
        doc.close()
        report.check("encrypted input exits 2", crop(encrypted, work / "y.pdf").returncode == 2)
        preview_out = work / "pv.pdf"
        run([str(CROPPER), str(sample), "-o", str(preview_out), "--preview", "--force", "-q"])
        report.check("preview writes no cropped PDF",
                     not preview_out.exists() and (work / "pv_preview.pdf").exists())

        print(f"\nTOTAL: {report.passed} passed, {len(report.failed)} failed")
        if report.failed:
            for name in report.failed:
                print(f"  failed: {name}")
            return 1
        return 0
    finally:
        if args.keep:
            print(f"\nwork directory kept at {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
