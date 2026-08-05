# oil_appss-

## PDF side-margin cropper

Trims the unnecessary left and right margins from scanned PDFs so the pages fill more of a
phone screen, without touching the top and bottom margins, page numbers, headers, footers,
footnotes or anything else near the edges.

The tool narrows each page's `/CropBox`, so the embedded scan images are carried over byte
for byte — nothing is stretched, resized or re-compressed — and the original file is never
modified.

```bash
cd .claude/skills/pdf-margin-cropper
pip install -r requirements.txt

python pdf_margin_cropper.py book.pdf --preview   # check the proposed crop first
python pdf_margin_cropper.py book.pdf             # writes book_cropped.pdf
```

Full documentation, including Windows setup instructions and the complete option list, is in
[`.claude/skills/pdf-margin-cropper/README.md`](.claude/skills/pdf-margin-cropper/README.md).
It is also packaged as a Claude Code skill, so Claude can drive it directly in this repo.
