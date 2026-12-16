# mo_football: أدوات المراهنات الإحصائية لمشروع mo

> **حالة الباكيج (ديسمبر 2026):** أُعيد بناء `tools/` و`sources/` و`config/` و`scripts/` و`tests/` داخل المشروع،
> وكلها تستعمل نفس معادلات التطبيق (`football_hunter/core`) بدون نسخ مكررة. الاختبارات: `python -m pytest -q`.
> غير موجود بعد: `kb/` (قاعدة معرفة الفيديوهات) وأمر تدريب الموديل `dixon_coles fit`.
> ملف الموديل `models/<DIV>.json` ينقرا بـ `DixonColes.load`، وبدونه الماسح بيشتغل على سعر Pinnacle العادل لحاله.

> ما في أي أداة بتضمن ربح. الأدوات بتساعدك تعرف السعر العادل، وتلاقي القيمة، وتدير رأسمالك، وتقيس إذا طريقتك فعلاً شغالة.

## شو جوّا الباكيج وين بيروح كل ملف

| الملف | شو بيعمل | مكانه بمشروعك |
|---|---|---|
| `tools/odds.py` | تحويل الأودز، حذف الهامش (Shin/Power/ضربي/جمعي)، EV، كيلي، CLV | `~/projects/mo/football/tools/` |
| `tools/dixon_coles.py` | موديل Dixon-Coles مع تخفيف زمني، وشبكة نتائج لكل الأسواق (1X2، أوفر/أندر، BTTS، آسيوي) | `~/projects/mo/football/tools/` |
| `tools/value_scanner.py` | بيقارن الموديل وسعر Pinnacle العادل بأفضل سعر بالسوق، وبيطلّع رهانات القيمة مع حجم الرهان | `~/projects/mo/football/tools/` |
| `tools/bet_tracker.py` | سجل الرهانات وCLV وROI واختبار t، وتقرير حسب الاستراتيجية | `~/projects/mo/football/tools/` |
| `tools/news_monitor.py` | مراقب الأخبار العامة القانوني: RSS، إصابات، تشكيلات، نافذة الـ60 دقيقة قبل المباراة، تنبيه تيليغرام اختياري | `~/projects/mo/football/tools/` |
| `tools/match_checklist.py` | قائمة فحص قبل الرهان بعلامة من 100 | `~/projects/mo/football/tools/` |
| `kb/knowledge_base_ar.md` | خلاصة 101 فيديو بالعربي | `~/projects/mo/football/kb/` |
| `kb/knowledge_base.json` | كل الملاحظات والقواعد والمعادلات، مع رابط كل فيديو | `~/projects/mo/football/kb/` |
| `kb/videos/*.jsonl` و`kb/video_list.tsv` | الملاحظات الخام وقائمة الفيديوهات | `~/projects/mo/football/kb/` |
| `config/sources.json` | مصادر الأخبار العامة وقائمة الفرق | `~/projects/mo/football/config/` |
| `config/settings.example.json` | الإعدادات: الرأسمال، المخاطرة، الدوريات | `~/projects/mo/football/config/` |
| `scripts/download_data.py` | تنزيل بيانات football-data.co.uk المجانية | `~/projects/mo/football/scripts/` |
| `scripts/build_kb.py` | يعيد بناء `knowledge_base.json` من الملاحظات | `~/projects/mo/football/scripts/` |
| `tests/test_tools.py` | 20 اختبار، كلهم ناجحين | `~/projects/mo/football/tests/` |

## التركيب على جهازك (Chromebook Linux)

```bash
cd ~/projects/mo
unzip ~/Downloads/mo_football.zip -d football_tmp
mv football_tmp/mo_football football && rmdir football_tmp
cd football
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q          # لازم يطلع: 20 passed
```

## الاستعمال اليومي

```bash
# 1) نزّل البيانات (الدوري الإنكليزي، آخر 3 مواسم، والمباريات الجاية)
python scripts/download_data.py --div E0 --seasons 2425 2526 2627

# 2) درّب الموديل
python -m tools.dixon_coles fit data/E0_2425.csv data/E0_2526.csv data/E0_2627.csv --save models/E0.json

# 3) دوّر على القيمة
python -m tools.value_scanner data/fixtures.csv --model models/E0.json --div E0 --bankroll 1000

# 4) قبل ما تراهن: افحص الأخبار وعلّم المباراة
python -m tools.news_monitor --config config/sources.json --fixtures data/fixtures.csv
python -m tools.match_checklist --edge 4 --agree yes --news confirmed --market sharp

# 5) سجّل الرهان، وبعد الصافرة سجّل سعر الإغلاق والنتيجة
python -m tools.bet_tracker add --match "Arsenal v Chelsea" --market 1X2 --selection home --odds 2.25 --stake 20 --p-final 0.47 --strategy value
python -m tools.bet_tracker close 1 --close-odds 2.10 3.50 3.60 --pick 0
python -m tools.bet_tracker settle 1 win
python -m tools.bet_tracker report
```

## مبادئ الأداة (من قاعدة المعرفة)

- **الاحتمال النهائي:** 30% من الموديل و70% من سعر Pinnacle بعد حذف الهامش. السوق أقوى من أي موديل بسيط.
- **قواعد الرهان:**
  - راهن بس إذا الـEV بأفضل سعر 2% أو أكتر.
  - الحجم: ربع كيلي، وبحد أقصى 2% من الرأسمال.
- **إذا الموديل والسوق مختلفين بأكتر من 10 نقاط:** الأداة ما بتراهن. بتقلك "افحص الأخبار".
- **المقياس الأساسي هو الـCLV.** الـROI ما بيعني شي قبل 300 رهان تقريباً.

## مراقب الأخبار: شو بيعمل وشو ما بيعمل

- **بيقرأ مصادر عامة بس:**
  - RSS من مواقع الأندية والدوريات والصحافة الموثوقة.
  - التشكيلات الرسمية اللي بتنزل قبل الصافرة بحوالي ساعة.
- **بينبهك قبل ما يتحرك السوق**، إذا إنت أسرع منه.
- **ما في:**
  - معلومات داخلية.
  - قنوات خاصة.
  - تخطي اشتراكات.
  - سكرابينغ ضد شروط المواقع.
- **تنبيه تيليغرام:** حط `TELEGRAM_BOT_TOKEN` و`TELEGRAM_CHAT_ID` بمتغيرات البيئة أو بملف `.env` محلي، وما ترفعه على git.

## مصادر البيانات

- **football-data.co.uk:** نتائج وأسعار إغلاق Pinnacle، مجاناً بصيغة CSV.
- **Understat:** للـxG (حطو كأعمدة إضافية، وبعدها استعمل `--home-col`/`--away-col`).
- **FBref:** وقّف الإحصاءات المتقدمة بكانون التاني 2026.
