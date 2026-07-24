# -*- coding: utf-8 -*-
"""
sticker_generator.py
--------------------
يبني ملصقاً (Sticker) قابلاً للطباعة يحوي كود QR.
عند مسح الكود بكاميرا أي طرف آخر تظهر معلومات جهة الاتصال
(الاسم، الرقم، العنوان) مع رابط يفتح الموقع الجغرافي على الخريطة.

Builds a printable QR sticker. Scanning the QR with any phone camera
reveals the contact info and opens the geographic location on a map.

الاستخدام:
    # من ملف رسالة
    python sticker_generator.py -i sample_message.txt -o sticker.svg

    # من stdin
    cat sample_message.txt | python sticker_generator.py -o sticker.svg

    # وضع الخريطة المباشر (المسح يفتح الخريطة فوراً)
    python sticker_generator.py -i msg.txt --mode map -o sticker.svg

يعتمد على مكتبة segno (pure-python) لتوليد الـ QR:
    pip install segno
"""

import argparse
import html
import sys
from typing import List

from parser import parse_message, Contact


# ---------------------------------------------------------------------------
# بناء محتوى الـ QR
# ---------------------------------------------------------------------------
def build_vcard(c: Contact) -> str:
    """
    vCard 3.0 يحمل كل الحقول + الموقع الجغرافي.
    عند المسح يعرض الهاتف بطاقة جهة اتصال، ورابط الخريطة قابل للنقر.
    """
    lines: List[str] = ["BEGIN:VCARD", "VERSION:3.0"]
    if c.name:
        lines.append(f"FN:{c.name}")
        lines.append(f"N:{c.name};;;;")
    if c.phone:
        lines.append(f"TEL;TYPE=CELL:{c.phone}")
    if c.address:
        # ADR: ;;street;city;;;country  — نضع العنوان كاملاً في حقل الشارع
        lines.append(f"ADR;TYPE=HOME:;;{c.address};;;;")
    if c.has_location:
        lines.append(f"GEO:{c.lat};{c.lng}")
    url = c.maps_url()
    if url:
        lines.append(f"URL:{url}")
    lines.append("END:VCARD")
    return "\r\n".join(lines)


def build_qr_payload(c: Contact, mode: str) -> str:
    """يختار محتوى الـ QR حسب الوضع."""
    if mode == "map":
        # المسح يفتح الخريطة مباشرة على الموقع
        return c.maps_url() or build_vcard(c)
    # الوضع الافتراضي: بطاقة كاملة (اسم/رقم/عنوان/موقع)
    return build_vcard(c)


# ---------------------------------------------------------------------------
# توليد مصفوفة الـ QR عبر segno
# ---------------------------------------------------------------------------
def qr_matrix(data: str):
    try:
        import segno
    except ImportError:
        sys.stderr.write(
            "\n[خطأ] مكتبة segno غير مثبّتة. ثبّتها بالأمر:\n"
            "    pip install segno\n\n"
        )
        raise
    qr = segno.make(data, error="m")
    # segno.matrix: صفوف من 0/1 (True/False)
    return [list(row) for row in qr.matrix], qr


# ---------------------------------------------------------------------------
# رسم الملصق كملف SVG قائم بذاته (يُطبع مباشرة)
# ---------------------------------------------------------------------------
def render_sticker_svg(c: Contact, mode: str = "vcard") -> str:
    payload = build_qr_payload(c, mode)
    matrix, _ = qr_matrix(payload)
    n = len(matrix)

    # أبعاد البطاقة (بوحدات SVG ~ نقاط)
    W, H = 620, 300
    pad = 20
    # منطقة الـ QR على اليمين
    qr_area = 200
    module = qr_area / n
    qr_x = W - pad - qr_area
    qr_y = (H - qr_area) / 2 + 10

    # وحدات الـ QR السوداء
    rects = []
    for r in range(n):
        for col in range(n):
            if matrix[r][col]:
                x = qr_x + col * module
                y = qr_y + r * module
                rects.append(
                    f'<rect x="{x:.2f}" y="{y:.2f}" '
                    f'width="{module:.2f}" height="{module:.2f}"/>'
                )
    qr_svg = "\n".join(rects)

    def esc(s: str) -> str:
        return html.escape(s or "")

    name = esc(c.name) or "—"
    phone = esc(c.phone) or "—"
    address = esc(c.address) or "—"

    # سطر الموقع
    if c.has_location:
        loc_line = f"{c.lat:.5f}, {c.lng:.5f}"
    elif c.address:
        loc_line = "بحث بالعنوان على الخريطة"
    else:
        loc_line = "—"
    loc_line = esc(loc_line)

    # تغليف العنوان الطويل على أسطر (تقطيع بسيط)
    def wrap(text: str, width: int = 26) -> List[str]:
        words, line, out = text.split(), "", []
        for w in words:
            if len(line) + len(w) + 1 > width:
                out.append(line)
                line = w
            else:
                line = (line + " " + w).strip()
        if line:
            out.append(line)
        return out[:3] or ["—"]

    addr_lines = wrap(address)
    addr_tspans = "\n".join(
        f'<tspan x="{W - pad - qr_area - 24}" dy="{0 if i == 0 else 22}">{ln}</tspan>'
        for i, ln in enumerate(addr_lines)
    )

    text_x = W - pad - qr_area - 24  # حافة النص اليمنى (RTL)

    svg = f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}"
     viewBox="0 0 {W} {H}" font-family="'Noto Naskh Arabic','Segoe UI',Tahoma,Arial,sans-serif">
  <defs>
    <linearGradient id="hdr" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0" stop-color="#0b7a4b"/>
      <stop offset="1" stop-color="#0f9d58"/>
    </linearGradient>
  </defs>

  <!-- إطار البطاقة -->
  <rect x="1" y="1" width="{W-2}" height="{H-2}" rx="18" ry="18"
        fill="#ffffff" stroke="#d0d7de" stroke-width="2"/>

  <!-- الترويسة -->
  <rect x="1" y="1" width="{W-2}" height="52" rx="18" ry="18" fill="url(#hdr)"/>
  <rect x="1" y="34" width="{W-2}" height="19" fill="url(#hdr)"/>
  <text x="{W-20}" y="34" text-anchor="end" direction="rtl"
        fill="#ffffff" font-size="22" font-weight="bold">بطاقة توصيل — Delivery Sticker</text>

  <!-- المعلومات النصية (RTL) -->
  <g direction="rtl" text-anchor="end" fill="#111827">
    <text x="{text_x}" y="92"  font-size="14" fill="#6b7280">الاسم</text>
    <text x="{text_x}" y="114" font-size="20" font-weight="bold">{name}</text>

    <text x="{text_x}" y="150" font-size="14" fill="#6b7280">الرقم</text>
    <text x="{text_x}" y="172" font-size="20" font-weight="bold" direction="ltr" text-anchor="end">{phone}</text>

    <text x="{text_x}" y="208" font-size="14" fill="#6b7280">العنوان</text>
    <text x="{text_x}" y="230" font-size="16">
      {addr_tspans}
    </text>
  </g>

  <!-- إطار الـ QR -->
  <rect x="{qr_x-10:.1f}" y="{qr_y-10:.1f}" width="{qr_area+20}" height="{qr_area+20}"
        rx="10" ry="10" fill="#ffffff" stroke="#e5e7eb" stroke-width="1.5"/>
  <g fill="#000000">
{qr_svg}
  </g>

  <!-- تذييل: تعليمات المسح -->
  <text x="{qr_x + qr_area/2:.1f}" y="{qr_y + qr_area + 24:.1f}"
        text-anchor="middle" font-size="12" fill="#0b7a4b" font-weight="bold">
    امسح الكود لعرض الموقع 📍
  </text>
  <text x="20" y="{H-16}" direction="rtl" text-anchor="start" font-size="11" fill="#9ca3af">
    الموقع: {loc_line}
  </text>
</svg>
"""
    return svg


# ---------------------------------------------------------------------------
# واجهة سطر الأوامر
# ---------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(
        description="توليد ملصق QR من رسالة واتساب (اسم/رقم/عنوان/موقع)."
    )
    ap.add_argument("-i", "--input", help="ملف الرسالة (افتراضياً stdin).")
    ap.add_argument("-o", "--output", default="sticker.svg",
                    help="ملف SVG الناتج (افتراضي sticker.svg).")
    ap.add_argument("--mode", choices=["vcard", "map"], default="vcard",
                    help="vcard=بطاقة كاملة | map=المسح يفتح الخريطة مباشرة.")
    ap.add_argument("--png", help="حفظ صورة QR فقط بصيغة PNG (يتطلب segno).")
    args = ap.parse_args(argv)

    if args.input:
        with open(args.input, encoding="utf-8") as f:
            text = f.read()
    else:
        text = sys.stdin.read()

    contact = parse_message(text)

    # طباعة ملخص للمستخدم
    sys.stderr.write("── تم استخراج البيانات ─────────────\n")
    sys.stderr.write(f"  الاسم   : {contact.name or '—'}\n")
    sys.stderr.write(f"  الرقم   : {contact.phone or '—'}\n")
    sys.stderr.write(f"  العنوان : {contact.address or '—'}\n")
    sys.stderr.write(f"  الموقع  : {contact.lat}, {contact.lng}\n")
    sys.stderr.write(f"  رابط الخريطة: {contact.maps_url() or '—'}\n")
    sys.stderr.write("────────────────────────────────────\n")

    svg = render_sticker_svg(contact, mode=args.mode)
    with open(args.output, "w", encoding="utf-8") as f:
        f.write(svg)
    sys.stderr.write(f"✔ تم إنشاء الملصق: {args.output}\n")

    if args.png:
        import segno
        segno.make(build_qr_payload(contact, args.mode), error="m").save(
            args.png, scale=8, border=2
        )
        sys.stderr.write(f"✔ تم حفظ صورة QR: {args.png}\n")


if __name__ == "__main__":
    main()
