# PDF side-margin cropper

Scanned books are usually printed with generous left and right margins. On a phone those
margins eat the screen width, so the text ends up tiny and you have to zoom and pan to read.
This tool measures where the print actually starts and ends on every page and narrows the
page to fit, so the text fills the screen.

**What it does not touch:** the top and bottom margins. Page numbers, running headers,
footers and footnotes keep their position exactly. Tables, figures and anything else near
the side edges are detected as content and stay inside the crop.

**Quality:** the tool edits each page's `/CropBox`, which changes only the *visible window*
of a page. The page content stream and the embedded scan images — their resolution, their
compression — are copied over byte for byte. Nothing is stretched, resized, resampled or
re-encoded, and your original file is never written to.

---

## Installing on Windows

### 1. Install Python

Download Python 3.10 or newer from <https://www.python.org/downloads/windows/> and run the
installer.

> **Tick "Add python.exe to PATH" on the first screen of the installer.** Without it Windows
> will not find Python from the command line.

Check it worked — press <kbd>Win</kbd>+<kbd>R</kbd>, type `powershell`, press Enter, then:

```powershell
py --version
```

You should see something like `Python 3.12.4`.

### 2. Get the tool onto your PC

Put `pdf_margin_cropper.py` and `requirements.txt` in a folder, for example
`C:\Tools\pdf-cropper`. Then open PowerShell in that folder:

```powershell
cd C:\Tools\pdf-cropper
```

### 3. Create a virtual environment (recommended)

This keeps the tool's packages separate from the rest of your system.

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If PowerShell refuses with *"running scripts is disabled on this system"*, allow local
scripts for your own account once, then activate again:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
.\.venv\Scripts\Activate.ps1
```

Your prompt now starts with `(.venv)`. To skip the virtual environment entirely, just leave
out these two commands and use `py -m pip` instead of `pip` below.

### 4. Install the dependencies

```powershell
pip install -r requirements.txt
```

That fetches PyMuPDF, NumPy and OpenCV — around 100 MB, so give it a minute.

---

## Using it

Everything below assumes PowerShell in the folder holding the script. Quote any path that
contains spaces.

### Step 1 — preview first

```powershell
python pdf_margin_cropper.py "C:\Users\Me\Books\book.pdf" --preview
```

This writes **`book_cropped_preview.pdf`** next to the original and writes no cropped PDF at
all. Open it and check the sample pages:

| Colour | Meaning |
|---|---|
| **Blue** lines | the detected edges of the physical sheet |
| **Red** lines | the detected content — the outermost print found on the page |
| **Green** lines | where the page will actually be cut |
| **Grey** shading | the part of the page that will disappear |

If the green lines sit comfortably outside every letter, table rule and page number, you are
good. Add `--preview-png` to get the samples as ordinary image files too.

### Step 2 — crop the whole book

```powershell
python pdf_margin_cropper.py "C:\Users\Me\Books\book.pdf"
```

This writes **`book_cropped.pdf`** next to the original and prints a summary:

```
====================================================================
SUMMARY
====================================================================
  Input                 : book.pdf
  Output                : book_cropped.pdf
  Mode                  : uniform (odd-even)
  Safety margin         : 4.0 mm per side
  Pages examined        : 312
  Pages cropped         : 308
  Pages left untouched  : 4
  Margin found          :
      even  left  16.1 mm, right  19.2 mm
      odd   left  18.3 mm, right  12.5 mm
  Width reduction       : avg 20.7%, max 22.7%
  Removed per side      : left avg 18.4 mm, right avg 17.6 mm
  Reasons pages were left untouched:
         3  blank or near-blank page
         1  low detection confidence
  File size             : 74.10 MB -> 74.11 MB
  Elapsed               : 41.3 s
====================================================================
```

### Common adjustments

```powershell
# keep more white space around the text
python pdf_margin_cropper.py book.pdf --safety-margin-mm 6

# gain as much screen width as possible
python pdf_margin_cropper.py book.pdf --safety-margin-mm 2

# let every page keep its own width instead of one crop for the book
python pdf_margin_cropper.py book.pdf --mode per-page

# tilted scans: measure accurately, output still lossless
python pdf_margin_cropper.py book.pdf --deskew

# try it on a few pages first
python pdf_margin_cropper.py book.pdf --pages "1-20" --output test.pdf

# see exactly what was measured on each page
python pdf_margin_cropper.py book.pdf --verbose
```

---

## How the cropping is decided

1. **Render for measurement.** Each page is rasterised in memory at `--dpi` (150 by default).
   This is only ever used to look at the page; it has no effect on output quality.
2. **Find the sheet.** The physical page is located inside any dark scanner border, so the
   border is not mistaken for print. The sheet is also used as a limit, which means a black
   scan edge on the left or right gets removed along with the margin.
3. **Find the content.** Uneven scanner lighting is flattened, ink is thresholded, and dust
   and speckle are discarded — a single grain in the margin must not block the crop. Every
   remaining mark counts, and the whole page height is scanned, so a footnote, a marginal
   note, a page number or a full-width table constrains the result. If the PDF carries an OCR
   text layer, its word boxes are merged in as well; whichever signal reaches further out
   wins.
4. **Score the confidence.** A page needs enough printed lines, and its horizontal bands have
   to broadly agree on where the text block starts and ends.
5. **Decide.** The crop is the content plus `--safety-margin-mm` on each side, kept on the
   sheet and capped by `--max-crop-percent`. In `uniform` mode the per-page measurements are
   pooled — separately for odd and even pages — and a low percentile is taken, so the
   narrowest margin in the group sets the crop and no page can be cut into. A page's own
   content always overrides the group figure.
6. **Skip when unsure.** Blank pages, implausibly narrow detections, low-confidence pages and
   pages where there is almost nothing to gain are copied through untouched and counted in
   the summary.

---

## All options

| Option | Default | What it does |
|---|---|---|
| `input` | — | the scanned PDF to read |
| `-o`, `--output` | `<input>_cropped.pdf` | where to write; may not be the input |
| `--force` | off | overwrite the output file if it already exists |
| `--mode {uniform,per-page}` | `uniform` | one crop for the document, or one per page |
| `--group {odd-even,all}` | `odd-even` | give odd and even pages their own crop |
| `--safety-margin-mm` | `4.0` | white space kept outside the content, per side |
| `--max-crop-percent` | `18` | most that may be removed from either side |
| `--min-gain-percent` | `1.0` | skip a page that would gain less than this |
| `--dpi` | `150` | analysis resolution; never affects output quality |
| `--ink-threshold` | `0.82` | ink is anything below this share of paper brightness |
| `--min-content-width-percent` | `35` | skip a page whose content looks narrower than this |
| `--min-confidence` | `0.55` | skip a page scoring below this (0–1) |
| `--outlier-percentile` | `2.0` | percentile of margins used for the uniform crop |
| `--ignore-text-layer` | off | use pixel analysis only, ignore any OCR text |
| `--deskew` | off | straighten pages before measuring; output stays lossless |
| `--deskew-render` | off | physically straighten tilted pages — **re-renders them** |
| `--max-skew-deg` | `5.0` | largest tilt that will be corrected |
| `--render-dpi` | `300` | resolution used when `--deskew-render` rebuilds a page |
| `--preview` | off | export annotated samples and stop |
| `--preview-pages` | `6` | how many samples |
| `--preview-dpi` | `120` | sample resolution |
| `--preview-png` | off | also write the samples as PNG files |
| `--pages` | all | e.g. `"1-40,55"`; other pages are copied unchanged |
| `-v`, `--verbose` | off | print the per-page measurement table |
| `-q`, `--quiet` | off | suppress progress and summary |

---

## Troubleshooting

**"python is not recognized"** — Python is not on your PATH. Use `py` instead of `python`,
or re-run the installer and tick *Add python.exe to PATH*.

**"running scripts is disabled on this system"** — see step 3 above:
`Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser`.

**"Missing required package(s)"** — the virtual environment is not active (your prompt should
start with `(.venv)`) or the install did not finish. Re-run
`pip install -r requirements.txt`.

**`ImportError: DLL load failed` from OpenCV** — install the Microsoft Visual C++
Redistributable (x64) from Microsoft, then reinstall with
`pip install --force-reinstall opencv-python-headless`.

**"is password-protected"** — remove the password first; the tool will not guess it.

**Nothing was cropped.** Look at the summary's skip reasons, then run `--verbose`. Usually
one of:
- the pages genuinely have little side margin;
- something real sits in the margin — a punch hole, a library stamp, a handwritten note. It
  is being protected on purpose. `--preview` will show you what;
- the scan is very dark or low contrast. Try `--ink-threshold 0.9`.

**Too little was cropped.** Check the summary first — if it says the cap decided the crop, the
pages simply have more margin than `--max-crop-percent` allows and raising it will recover real
width. A scan sitting on a larger sheet than it needs (an A5 book scanned onto A4, say) easily
has 25 % of margin on each side, well past the default 18 %:

```powershell
python pdf_margin_cropper.py book.pdf --max-crop-percent 32
```

Otherwise lower `--safety-margin-mm`, or use `--mode per-page` if the pages vary a lot.

**Too much was cropped / something got cut.** Raise `--safety-margin-mm`, raise
`--min-confidence`, and send the preview PDF along when reporting it.

**Output file is the same size as the input.** Expected. The scan images are untouched — only
the visible window changed. That is what makes it lossless.

**Long path errors on Windows.** Move the PDF somewhere shorter such as `C:\scans\`, or
enable long paths in Windows settings.

---

## Testing

```powershell
python tools\run_tests.py
```

That is the whole suite: it builds the fixture, runs the cropper across every mode and input
shape, and checks each result. Expect `TOTAL: 28 passed, 0 failed`.

Three tools sit behind it, each useful on its own.

**`tools\make_sample_pdf.py`** builds a synthetic 14-page "scanned book" containing the cases
that break naive croppers: wider inner margins that swap between odd and even pages, dark
scanner borders, sheets lying askew on the platen, a footnote block set wider than the body, a
full-width table, a figure close to the paper edge, dust in the margins, a blank leaf, and two
right-to-left pages with the margins mirrored.

**`tools\verify_crop.py`** is the check that matters. Give it an original and a cropped file
and it confirms the output is an exact horizontal sub-image of the input — so nothing was
scaled, stretched or resampled — and that no real ink falls outside that window, so nothing
was cut. It exits 0 or 1, so it works as a plain test command:

```powershell
python tools\verify_crop.py book.pdf book_cropped.pdf
```

**`tools\page_from_screenshot.py`** lets you test against a page of your own without needing
the PDF. Screenshot the page in your phone's PDF viewer, and it finds the page between the
viewer's letterbox bands and wraps it as a single-page PDF. If you drew on the screenshot to
mark the crop you wanted, `--strip-ink red` erases the annotation first — otherwise the ink
counts as content — and reports where it was, so you can compare it against what the cropper
decides:

```powershell
python tools\page_from_screenshot.py page.jpg -o real_page.pdf --strip-ink red
python pdf_margin_cropper.py real_page.pdf --preview --preview-png
python tools\run_tests.py --real-page real_page.pdf
```
