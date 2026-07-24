# 📦 معالج ملصقات الواتساب — WhatsApp QR Sticker Processor

كود يأخذ رسالة من الواتساب، يستخرج منها **الاسم** و**الرقم** و**العنوان**،
ويُرتّبها على شكل **ملصق (Sticker)** يحوي **كود QR**. عند مسح الكود بكاميرا أي
طرف آخر تظهر المعلومات، ومن ضمنها **الموقع الجغرافي على الخريطة**.

Takes a WhatsApp message, extracts the **name / phone / address**, and lays
them out as a printable **QR sticker**. When anyone scans the QR with a phone
camera, the contact details appear — including a link that opens the
**geographic location on a map**.

---

## المكوّنات / Components

| الملف | الوصف |
|------|-------|
| **`index.html`** | تطبيق متصفح كامل يعمل بلا إنترنت (لا يحتاج تثبيت). الصق الرسالة → ملصق QR جاهز للطباعة. |
| **`parser.py`** | محلّل الرسالة: يستخرج الاسم/الرقم/العنوان/الإحداثيات (عربي + إنجليزي). |
| **`sticker_generator.py`** | أداة سطر أوامر تولّد ملصق `SVG` (وصورة `PNG` اختيارية) عبر مكتبة `segno`. |
| **`qrcodegen.js`** | مولّد كود QR لطرف المتصفح (رخصة MIT — Project Nayuki). |
| **`sample_message.txt`** | رسالة مثال للتجربة. |

---

## الطريقة الأسهل: المتصفح / Easiest: the browser app

افتح `index.html` في أي متصفح (لا يحتاج خادم ولا إنترنت لتوليد الكود):

1. الصق رسالة الواتساب في المربّع.
2. اضغط **«تحليل الرسالة»** — تُملأ الحقول تلقائياً (يمكن تعديلها).
3. اضغط **«توليد الملصق»** ثم **«تنزيل PNG / SVG»** أو **«طباعة»**.

> خريطة المعاينة داخل الصفحة من OpenStreetMap وتتطلب إنترنت، أمّا **كود الـ QR
> نفسه فيُولَّد بالكامل داخل المتصفح بلا إنترنت**.

---

## أداة سطر الأوامر / Command-line tool

```bash
pip install -r requirements.txt        # يثبّت segno (Pure-Python)

# من ملف
python sticker_generator.py -i sample_message.txt -o sticker.svg

# من stdin
cat sample_message.txt | python sticker_generator.py -o sticker.svg

# حفظ صورة QR منفصلة أيضاً
python sticker_generator.py -i sample_message.txt -o sticker.svg --png qr.png

# وضع «الخريطة المباشر»: المسح يفتح الموقع على الخريطة فوراً
python sticker_generator.py -i sample_message.txt --mode map -o sticker.svg
```

استخراج الحقول فقط (JSON):

```bash
python parser.py < sample_message.txt
```

---

## صيغة الرسالة المدعومة / Supported message format

يتعرّف المحلّل على الوسوم بالعربية والإنجليزية، ويلتقط الرقم والإحداثيات تلقائياً
حتى بدون وسوم:

```
الاسم: حمزة ناجي عبد
الرقم: 07701234567
العنوان: بغداد - الكرادة - قرب جامع بنية - محلة 909 دار 12
الموقع: https://www.google.com/maps/@33.315241,44.366096,17z
```

- **الاسم** — `الاسم / اسم / name / customer …`
- **الرقم** — `الرقم / موبايل / phone / whatsapp …` (يُنظَّف تلقائياً، يدعم `+`)
- **العنوان** — `العنوان / عنوان / address / location …`
- **الموقع** — من إحداثيات صريحة `lat,lng` أو من رابط خرائط جوجل (`@lat,lng` أو `?q=lat,lng`)
- تُحوَّل الأرقام العربية/الفارسية (٠١٢…) إلى لاتينية تلقائياً.

---

## ماذا يحوي كود الـ QR؟ / What the QR encodes

| الوضع | المحتوى | عند المسح بالكاميرا |
|------|---------|----------------------|
| `vcard` (افتراضي) | بطاقة **vCard 3.0** كاملة: الاسم + الهاتف + العنوان + `GEO` + رابط الخريطة | يعرض الهاتف بطاقة جهة اتصال جاهزة للحفظ، ورابط الموقع قابل للنقر لفتح الخريطة. |
| `map` | رابط **Google Maps** مباشر للإحداثيات/العنوان | يفتح الموقع على الخريطة فوراً. |

رابط الموقع يُبنى بالصيغة الرسمية:
`https://www.google.com/maps/search/?api=1&query=<lat>,<lng>`
ويعمل على Android و iOS.

---

## ملاحظات / Notes

- كل توليد الأكواد يجري **محلياً**؛ لا تُرسَل بيانات جهات الاتصال إلى أي خادم.
- ملف `SVG` متجهي — يُطبع بأي دقة دون فقدان الوضوح.
- للنص العربي داخل `SVG`، يعتمد العرض على تشكيل المتصفح/العارض للحروف
  (يظهر سليماً في المتصفحات وبرامج الطباعة الحديثة).
