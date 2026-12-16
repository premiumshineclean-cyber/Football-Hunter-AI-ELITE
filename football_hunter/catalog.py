"""Single source of truth for the Arabic command directory (/help and /menu)."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CommandInfo:
    name: str
    description: str
    usage: str = ""


@dataclass(frozen=True)
class Category:
    key: str
    title: str
    summary: str
    commands: tuple[CommandInfo, ...]


CATALOG: tuple[Category, ...] = (
    Category("start", "🚀 البداية والمساعد", "التعريف بالبوت والمساعد الذكي", (
        CommandInfo("start", "تعريف سريع بالمنظومة"),
        CommandInfo("menu", "القائمة التفاعلية لكل الأدوات"),
        CommandInfo("help", "دليل كل الأوامر مع أمثلة"),
        CommandInfo("ask", "اسأل المساعد الذكي عن كرة القدم والتحليل", "/ask question:..."),
    )),
    Category("intel", "🧠 محرك الذكاء — أقوى النتائج", "دمج النموذج والشكل والسوق وElo وفلترة الأقوى", (
        CommandInfo("strongest", "أقوى الاختيارات بعد دمج كل المصادر وفلترة صارمة", "/strongest mode:value days:2"),
        CommandInfo("deep_match", "فك شفرة المباراة: كل المحركات (نموذج، Elo، شوطان، ركنيات، سوق، أنماط) في تقرير واحد",
                    "/deep_match fixture_id:123"),
        CommandInfo("matchreport", "ملف شامل لمباراة: نموذج، شكل، سوق، Elo، أخبار، محاكاة، حكم نهائي",
                    "/matchreport fixture_id:123"),
        CommandInfo("market", "عمق السوق: إجماع الشركات، خط Pinnacle، أفضل سعر، الهامش، الحركة",
                    "/market fixture_id:123"),
        CommandInfo("sharpvalue", "أسعار شركات أعلى من الخط الحاد العادل (قيمة مقابل Pinnacle)"),
        CommandInfo("arbitrage", "فرص المراجحة النظرية بين الشركات مع توزيع المبالغ"),
        CommandInfo("movers", "أكبر تحركات الأسعار (دخول المال الذكي / ابتعاد السوق)"),
        CommandInfo("unibet", "أسعار Unibet لمباراة ومقارنتها بالسوق والخط الحاد", "/unibet fixture_id:123"),
        CommandInfo("steam", "حركات السعر المفاجئة في خط Pinnacle الحاد + الشركات التي لم تلحق + سجل التنبيهات",
                    "/steam hours:6"),
        CommandInfo("record", "سجل أداء البوت: النتائج والربح والتفوق على سعر الإغلاق", "/record days:30"),
        CommandInfo("daily_elite", "أقوى اختيارات اليوم عبر كل الدوريات مع فلتر احتمال اختياري", "/daily_elite limit:10"),
        CommandInfo("correct_score", "أرجح النتائج الدقيقة باحتمال كل نتيجة ومحاكاة", "/correct_score fixture_id:123"),
        CommandInfo("league_monitor", "مراقبة كل الدوريات: أنماط الفرق الأقوى من الصدفة إحصائياً"),
        CommandInfo("accuracy", "دقة نموذج الأهداف على نتائج حقيقية: قبل التصحيح وبعده ومقارنة بالسوق"),
    )),
    Category("matches", "⚽ المباريات والتحليل", "قوائم المباريات وتحليل كل مباراة", (
        CommandInfo("today", "مباريات اليوم (توقيت أمستردام)"),
        CommandInfo("tomorrow", "مباريات الغد"),
        CommandInfo("live", "المباريات المباشرة"),
        CommandInfo("searchmatch", "ابحث عن مباراة باسم فريق أو فريقين", "/searchmatch match_name:Arsenal vs Chelsea"),
        CommandInfo("analyze", "نموذج الأهداف والاحتمالات والأسعار العادلة", "/analyze fixture_id:123"),
        CommandInfo("agents", "تقرير ثمانية وكلاء إحصائيين", "/agents fixture_id:123"),
        CommandInfo("simulate", "محاكاة 20 ألف نتيجة محتملة", "/simulate fixture_id:123"),
        CommandInfo("teamdna", "هوية الفريق وشكله في آخر 10 مباريات", "/teamdna team:Arsenal"),
        CommandInfo("team_intelligence", "ملف الفريق الكامل: Elo ومركزه، الشكل، الأنماط، الركنيات، الشوطان، القادم",
                    "/team_intelligence team:Arsenal"),
        CommandInfo("corners", "ركنيات وكروت المباراة: شكل الفريقين والمدى المتوقع (وصفي)", "/corners fixture_id:123"),
        CommandInfo("halves", "تحليل الشوطين: أهداف كل شوط ونتيجته واحتمالات أكثر/أقل داخله", "/halves fixture_id:123"),
    )),
    Category("hunt", "🎯 صيد الفرص والترتيب", "فحص كل المباريات وترتيب الفرص", (
        CommandInfo("hunter", "صائد الفرص لكل الأسواق"),
        CommandInfo("drawhunter", "صائد التعادل"),
        CommandInfo("goalshunter", "صائد الأهداف"),
        CommandInfo("topopportunities", "أقوى الفرص خلال يومين"),
        CommandInfo("highestprobability", "أعلى 10 احتمالات تحفظية"),
        CommandInfo("bestvalue", "أفضل 10 فرص قيمة بأسعار حقيقية"),
        CommandInfo("valuebets", "رهانات القيمة المتوقعة"),
    )),
    Category("cards", "🎟️ بناء البطاقات", "بطاقات من مباريات مختلفة بأسعار حديثة", (
        CommandInfo("ticket", "بطاقة حسب مستوى المخاطرة", "/ticket risk:متوسط size:3"),
        CommandInfo("smartbuilder", "البناء الذكي حسب المخاطرة والأسواق والمدة"),
        CommandInfo("slim_kaart_builder", "بانية بطاقات ذكية تصل لسعر إجمالي مطلوب بأعلى احتمال ممكن",
                    "/slim_kaart_builder target_odds:20"),
        CommandInfo("uclcards", "بطاقات دوري الأبطال 50+ للغد"),
    )),
    Category("external", "🌐 الاستخبارات الخارجية", "أخبار، إصابات، تصنيفات، واستخراج بيانات المواقع", (
        CommandInfo("news", "آخر أخبار الفريق مصنفة وموزونة حسب موثوقية المصدر", "/news team:Liverpool"),
        CommandInfo("injuries", "عناوين الإصابات والإيقافات لفريقي المباراة", "/injuries fixture_id:123"),
        CommandInfo("lineups", "أخبار التشكيلات المتوقعة لفريقي المباراة", "/lineups fixture_id:123"),
        CommandInfo("elo", "تصنيف Elo الداخلي للفريق ومركزه واحتمالات مبارياته", "/elo team:Real Madrid"),
        CommandInfo("webextract", "المستخرج الذكي: فك ترميز البيانات المضمنة في صفحة عامة (للمشرفين)",
                    "/webextract url:https://..."),
    )),
    Category("tools", "🧮 الأدوات والحاسبات", "حسابات سريعة ودقيقة", (
        CommandInfo("oddscalc", "هامش الشركة والاحتمالات العادلة لأي أسعار", "/oddscalc odds1:1.9 odds2:3.5 odds3:4.2"),
        CommandInfo("stakecalc", "القيمة المتوقعة ومعيار كيلي وحجم الرهان الآمن", "/stakecalc odds:2.1 probability:52"),
        CommandInfo("backtest", "اختبار رجعي بلا تسرب مع العائد مقابل أسعار الإغلاق"),
    )),
    Category("history", "📸 السجل والأداء", "تذاكرك وأداؤك وأنماط الخسارة", (
        CommandInfo("upload", "قراءة صورة تذكرة واستخراج الاختيارات"),
        CommandInfo("history", "سجل الاختيارات المحفوظة"),
        CommandInfo("performance", "مؤشرات أدائك التاريخي"),
        CommandInfo("lossreview", "تحليل أنماط الخسائر"),
        CommandInfo("learning_memory", "ذاكرة التعلم: رهاناتك مقابل النتائج الحقيقية ورأي النموذج وقتها",
                    "/learning_memory days:0"),
    )),
    Category("system", "🩺 البيانات وحالة النظام", "المصادر والتشخيص والمزامنة", (
        CommandInfo("sources", "حالة كل مصادر البيانات"),
        CommandInfo("debugdata", "تشخيص الاتصال والمزامنة دون كشف المفاتيح"),
        CommandInfo("refresh", "تحديث مباريات اليوم والغد والمباشرة (للمشرفين)"),
        CommandInfo("dashboard", "رابط صفحة الأداء على الويب: السجل ومنحنى الربح والتنبيهات ودقة النموذج (للمشرفين)"),
        CommandInfo("syncall", "مزامنة شاملة: نتائج، أسعار إغلاق، أسعار، Elo (للمشرفين)"),
    )),
)


def all_command_names() -> list[str]:
    return [cmd.name for category in CATALOG for cmd in category.commands]


def category(key: str) -> Category | None:
    return next((c for c in CATALOG if c.key == key), None)


def field_value(cat: Category, detailed: bool = False) -> str:
    if not detailed:
        return " · ".join(f"`/{c.name}`" for c in cat.commands)
    lines = []
    for c in cat.commands:
        lines.append(f"`/{c.name}` — {c.description}" + (f"\n  ↳ مثال: `{c.usage}`" if c.usage else ""))
    return "\n".join(lines)[:1024]
