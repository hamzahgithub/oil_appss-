# -*- coding: utf-8 -*-
"""
parser.py
---------
يحلّل رسالة واتساب نصية ويستخرج منها: الاسم، رقم الهاتف، العنوان،
والموقع الجغرافي (إحداثيات) إن وُجد.

Parses a free-form WhatsApp message and extracts:
  - name    (الاسم)
  - phone   (الرقم)
  - address (العنوان)
  - lat/lng (الإحداثيات) — from an explicit "lat,lng" or a Google Maps link

يدعم الوسوم بالعربية والإنجليزية، كما يستطيع التعرف على الرقم والإحداثيات
تلقائياً حتى لو لم توضع لها وسوم.
"""

import re
from dataclasses import dataclass, asdict
from typing import Optional, Dict


# ---------------------------------------------------------------------------
# مرادفات الوسوم (labels) — كل قائمة تُطابق حقلاً واحداً
# ---------------------------------------------------------------------------
FIELD_LABELS = {
    "name": [
        "الاسم", "الإسم", "اسم", "الأسم",
        "name", "full name", "customer", "الزبون", "المستلم", "العميل",
    ],
    "phone": [
        "الرقم", "رقم", "الهاتف", "هاتف", "الموبايل", "موبايل",
        "الجوال", "جوال", "التلفون", "تلفون", "الواتساب", "واتساب",
        "phone", "tel", "telephone", "mobile", "whatsapp", "no", "number",
    ],
    "address": [
        "العنوان", "عنوان", "السكن", "المنطقة", "الموقع", "موقع التسليم",
        "address", "location", "addr", "area",
    ],
    "coords": [
        "الاحداثيات", "الإحداثيات", "احداثيات", "إحداثيات",
        "coords", "coordinates", "gps", "latlng", "lat,lng", "geo",
    ],
}

# مجموعة محارف الفاصل (بدون أقواس) لإعادة استخدامها داخل/خارج صنف المحارف
_SEP_CHARS = r":：\-=•"
# صنف محارف الفاصل الجاهز
_LABEL_SEP = f"[{_SEP_CHARS}]"

# نمط رقم الهاتف: يقبل + و () و مسافات وشرطات، بطول 7 خانات فأكثر
_PHONE_RE = re.compile(r"(?<!\d)(\+?\(?\d[\d\-\s\(\)]{6,}\d)(?!\d)")

# نمط الإحداثيات "خط العرض , خط الطول"
_COORD_RE = re.compile(
    r"(-?\d{1,3}\.\d{3,})\s*,\s*(-?\d{1,3}\.\d{3,})"
)

# روابط خرائط جوجل الشائعة التي تحوي الإحداثيات
_GMAPS_AT_RE = re.compile(r"@(-?\d{1,3}\.\d+),(-?\d{1,3}\.\d+)")
_GMAPS_Q_RE = re.compile(r"[?&](?:q|query|ll|destination)=(-?\d{1,3}\.\d+),(-?\d{1,3}\.\d+)")


@dataclass
class Contact:
    name: str = ""
    phone: str = ""
    address: str = ""
    lat: Optional[float] = None
    lng: Optional[float] = None

    def as_dict(self) -> Dict:
        return asdict(self)

    @property
    def has_location(self) -> bool:
        return self.lat is not None and self.lng is not None

    def maps_url(self) -> str:
        """رابط خرائط جوجل الذي يفتح الموقع على الخريطة عند مسح الكود."""
        if self.has_location:
            return f"https://www.google.com/maps/search/?api=1&query={self.lat},{self.lng}"
        if self.address:
            from urllib.parse import quote
            return f"https://www.google.com/maps/search/?api=1&query={quote(self.address)}"
        return ""


def _normalize_digits(text: str) -> str:
    """يحوّل الأرقام العربية/الفارسية إلى أرقام لاتينية."""
    arabic = "٠١٢٣٤٥٦٧٨٩"
    persian = "۰۱۲۳۴۵۶۷۸۹"
    table = {ord(a): str(i) for i, a in enumerate(arabic)}
    table.update({ord(p): str(i) for i, p in enumerate(persian)})
    return text.translate(table)


def _clean_phone(raw: str) -> str:
    """يزيل الرموز غير الرقمية مع الإبقاء على '+' البادئة."""
    raw = raw.strip()
    plus = raw.startswith("+")
    digits = re.sub(r"\D", "", raw)
    return ("+" + digits) if plus else digits


def _match_label(token: str) -> Optional[str]:
    """يعيد اسم الحقل إذا طابق الوسم أحد المرادفات."""
    t = token.strip().lower()
    for field, labels in FIELD_LABELS.items():
        if t in labels:
            return field
    return None


def parse_message(message: str) -> Contact:
    """
    يحلّل الرسالة ويعيد كائن Contact.

    الاستراتيجية:
      1) تقسيم الرسالة إلى أسطر ومطابقة الوسوم (الاسم: ... / phone: ...).
      2) استخلاص الإحداثيات من نص صريح أو من رابط خرائط جوجل.
      3) إن لم يُذكر الرقم بوسمٍ، يُلتقط تلقائياً بأول تسلسل يشبه رقم هاتف.
      4) إن لم يُذكر الاسم بوسم، يُؤخذ أول سطر نصي غير الرقم/العنوان.
    """
    contact = Contact()
    message = _normalize_digits(message or "")

    # (2) الإحداثيات من رابط خرائط جوجل أولاً (أدق مصدر)
    for rgx in (_GMAPS_AT_RE, _GMAPS_Q_RE, _COORD_RE):
        m = rgx.search(message)
        if m:
            contact.lat = float(m.group(1))
            contact.lng = float(m.group(2))
            break

    lines = [ln.strip() for ln in message.splitlines() if ln.strip()]
    leftover = []

    for line in lines:
        # يفصل الوسم عن القيمة عند أول فاصل
        m = re.match(rf"^\s*([^\s{_SEP_CHARS}]+(?:\s+[^\s{_SEP_CHARS}]+)?)\s*{_LABEL_SEP}\s*(.+)$", line)
        if m:
            field = _match_label(m.group(1))
            value = m.group(2).strip()
            if field == "name" and not contact.name:
                contact.name = value
                continue
            if field == "phone" and not contact.phone:
                pm = _PHONE_RE.search(value)
                contact.phone = _clean_phone(pm.group(1) if pm else value)
                continue
            if field == "address" and not contact.address:
                contact.address = value
                continue
            if field == "coords" and not contact.has_location:
                cm = _COORD_RE.search(value)
                if cm:
                    contact.lat = float(cm.group(1))
                    contact.lng = float(cm.group(2))
                continue
        leftover.append(line)

    # (3) التقاط الرقم تلقائياً من بقية النص
    if not contact.phone:
        for line in leftover:
            pm = _PHONE_RE.search(line)
            if pm:
                contact.phone = _clean_phone(pm.group(1))
                break

    # (4) التقاط الاسم تلقائياً: أول سطر لا يحوي رقماً ولا رابطاً
    if not contact.name:
        for line in leftover:
            if _PHONE_RE.search(line):
                continue
            if "http" in line.lower() or _COORD_RE.search(line):
                continue
            contact.name = line
            break

    # (بديل للعنوان) إن لم يُذكر بوسم، خذ أطول سطر متبقٍ غير الاسم/الرقم
    if not contact.address:
        candidates = [
            ln for ln in leftover
            if ln != contact.name
            and not _PHONE_RE.search(ln)
            and "http" not in ln.lower()
            and not _COORD_RE.search(ln)
        ]
        if candidates:
            contact.address = max(candidates, key=len)

    return contact


if __name__ == "__main__":
    import sys, json
    text = sys.stdin.read() if not sys.argv[1:] else " ".join(sys.argv[1:])
    c = parse_message(text)
    out = c.as_dict()
    out["maps_url"] = c.maps_url()
    print(json.dumps(out, ensure_ascii=False, indent=2))
