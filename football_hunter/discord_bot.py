import asyncio
import os
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from football_hunter import MODEL_VERSION, service as S
from football_hunter.analytics import tickets as T, personal, agents, opportunity as O
from football_hunter.analytics.odds import fair_odds
from football_hunter.analytics.risk import WARNING
from football_hunter.analytics import lossreview as LR
from football_hunter.analytics.backtest import backtest
from football_hunter.analytics import rankings as R
from football_hunter.analytics import simulation as SIM, team_dna as TD
from football_hunter.ai.router import AIRouter, build_providers as ai_build
from football_hunter.catalog import CATALOG, category as catalog_category, field_value
from football_hunter.config import get_settings
from football_hunter.db import models as D
from football_hunter.db.session import session_scope
from football_hunter.vision import ocr
from football_hunter.data.providers import age_hours


def allowed(interaction):
    raw = os.getenv("DISCORD_ALLOWED_USER_IDS", "")
    ids = {int(x.strip()) for x in raw.split(",") if x.strip().isdigit()}
    return not ids or interaction.user.id in ids


async def deny(interaction):
    await interaction.response.send_message("غير مسموح لك باستخدام هذا البوت.", ephemeral=True)


async def send_text(interaction, text: str):
    """Send possibly-long text within Discord limits: plain content up to 2000, else an embed.

    A long list (more leagues now means longer outputs) would otherwise exceed Discord's
    2000-character content limit and raise a 400, so overflow is sent as an embed (4096).
    """
    if len(text) <= 2000:
        await interaction.followup.send(text)
    else:
        await interaction.followup.send(embed=discord.Embed(description=text[:4096], color=discord.Color.blurple()))


def fixture_line(f):
    ko = f.kickoff
    if ko.tzinfo is None:
        ko = ko.replace(tzinfo=timezone.utc)
    ko = ko.astimezone(S.AMSTERDAM)
    score = f" — {f.home_goals}:{f.away_goals}" if f.home_goals is not None and f.away_goals is not None else ""
    states = {"SCHEDULED": "مجدولة", "TIMED": "مجدولة", "IN_PLAY": "مباشرة",
              "LIVE": "مباشرة", "PAUSED": "استراحة", "FINISHED": "انتهت",
              "POSTPONED": "مؤجلة", "CANCELLED": "ملغاة",
              "INTERRUPTED": "متوقفة", "SUSPENDED": "معلقة"}
    return (f"**#{f.id}** {ko:%d-%m %H:%M} · {f.home_team.name} × {f.away_team.name}"
            f"{score} · {f.league.name if f.league else 'غير معروف'} · {states.get(f.status, 'حالة غير معروفة')} · {f.source}")


def fixture_lines(rows):
    """One line per real fixture; records of the same match from other sources are listed, not repeated."""
    lines = []
    for group in S.group_fixtures(list(rows)):
        additional = sorted({x.source for x in group[1:] if x.source != group[0].source})
        line = fixture_line(group[0])
        if additional:
            line += " · مصادر إضافية: " + "، ".join(additional)
        lines.append(line)
    return lines


async def send_fixture_pages(i, lines, note, title="⚽ المباريات", per_page=10, empty="لا توجد مباريات في البيانات المتاحة."):
    pages = [lines[n:n + per_page] for n in range(0, len(lines), per_page)] or [[]]
    def embed(index):
        body = "\n".join(pages[index]) if pages[index] else empty
        result = discord.Embed(title=title, description=body[:4000], color=discord.Color.blurple())
        result.set_footer(text=f"توقيت أمستردام · صفحة {index + 1}/{len(pages)} · {note}"[:2048])
        return result
    if len(pages) == 1:
        return await i.followup.send(embed=embed(0))
    view = discord.ui.View(timeout=300)
    index = 0
    previous = discord.ui.Button(label="السابق", style=discord.ButtonStyle.secondary, disabled=True)
    following = discord.ui.Button(label="التالي", style=discord.ButtonStyle.secondary)
    async def turn(interaction, delta):
        nonlocal index
        if interaction.user.id != i.user.id:
            return await interaction.response.send_message("هذه القائمة ليست لك.", ephemeral=True)
        index += delta
        previous.disabled = index == 0
        following.disabled = index == len(pages) - 1
        await interaction.response.edit_message(embed=embed(index), view=view)
    async def back(interaction):
        await turn(interaction, -1)
    async def forward(interaction):
        await turn(interaction, 1)
    previous.callback, following.callback = back, forward
    view.add_item(previous)
    view.add_item(following)
    await i.followup.send(embed=embed(0), view=view)


def opportunity_block(rank, r):
    fx, a, m = r["fixture"], r["analysis"], r["market"]
    lo, hi = m["interval"]
    ko = fx.kickoff if fx.kickoff.tzinfo else fx.kickoff.replace(tzinfo=timezone.utc)
    lines = [f"**{rank}. {fx.home_team.name} - {fx.away_team.name}** · #{fx.id}",
             f"🏆 {fx.league.name if fx.league else 'منافسة غير محددة'} · 🕒 {ko.astimezone(S.AMSTERDAM).strftime('%d/%m %H:%M')}",
             f"🎯 {m['label']}: احتمال تقديري {m['probability']:.0%} (نطاق {lo:.0%}–{hi:.0%}) · عينة {m['sample']}",
             f"📊 الإمكانية {m['potential']}/100 · الموثوقية {a['reliability']}/100 · الجودة العامة {m['overall']}/100 · الثقة: **{m['confidence']}**"]
    if m["reasons_for"]:
        lines.append("✅ " + m["reasons_for"][0])
    if m["reasons_against"]:
        lines.append("⚠️ " + m["reasons_against"][0])
    if a["risks"]:
        lines.append("🚩 " + a["risks"][0])
    return "\n".join(lines)


HUNT_BOT = {}


def menu_embed():
    embed = discord.Embed(
        title="⚽ Football Hunter AI ELITE",
        description=("منظومة تحليل كروي عربية تجمع النتائج والأسعار من عدة مصادر، تدمجها وتفلتر أقوى النتائج.\n"
                     "اختر قسماً من القائمة بالأسفل لعرض أدواته بالتفصيل."),
        color=discord.Color.blurple(),
    )
    for cat in CATALOG:
        embed.add_field(name=cat.title, value=field_value(cat), inline=False)
    embed.set_footer(text="التحليل احتمالي وليس ضماناً للنتائج. تنفيذ الرهان يدوي فقط.")
    return embed


async def refresh_betting_inputs(bot, days=3):
    """Refresh upcoming fixtures and bookmaker odds before building user-facing cards."""
    errors = []
    now = datetime.now(timezone.utc)
    refresh = getattr(bot, "refresh_fixtures", None)
    if refresh:
        try:
            source_errors, _ = await refresh(now, now + timedelta(days=days))
            errors.extend(source_errors)
        except Exception as exc:
            errors.append(f"تحديث المباريات: {type(exc).__name__}")
    odds_providers = getattr(bot, "odds_providers", None) or ([getattr(bot, "odds_provider", None)] if getattr(bot, "odds_provider", None) else [])
    if odds_providers:
        try:
            lock = getattr(bot, "sync_lock", None)
            if lock:
                async with lock:
                    with session_scope() as s:
                        for provider in odds_providers:
                            count, odds_errors = await S.sync_odds(s, provider)
                            errors.extend(odds_errors)
                            if count:
                                errors.append(f"تم تحديث {count} سعراً من {provider.name}")
            else:
                with session_scope() as s:
                    for provider in odds_providers:
                        count, odds_errors = await S.sync_odds(s, provider)
                        errors.extend(odds_errors)
                        if count:
                            errors.append(f"تم تحديث {count} سعراً من {provider.name}")
        except Exception as exc:
            errors.append(f"تحديث الأسعار: {type(exc).__name__}")
    else:
        errors.append("مزود الأسعار غير مضبوط؛ تحقق من PINNFEED_KEY في Railway.")
    return errors


def statistical_card(scans, size=3):
    """Create a clearly-labelled research shortlist without inventing bookmaker odds."""
    ranked = S.rank_opportunities(scans)
    selected, seen = [], set()
    for item in ranked:
        fixture = item["fixture"]
        if fixture.id in seen:
            continue
        seen.add(fixture.id)
        selected.append(item)
        if len(selected) >= size:
            break
    return selected


async def hunt(i, market=None, league=None, days=3, title="🎯 صائد الفرص"):
    if not allowed(i):
        return await deny(i)
    await i.response.defer(thinking=True)
    errors = await refresh_betting_inputs(HUNT_BOT.get("bot"), days=days) if HUNT_BOT.get("bot") else []
    def scan():
        # Runs in a worker thread: the statistical scan must not block the Discord event loop.
        with session_scope() as s:
            finished = s.query(D.Fixture).filter(D.Fixture.status == "FINISHED").count()
            scans = S.scan_opportunities(s, days=days, league=league)
            ranked = S.rank_opportunities(scans, market)
            skipped = sum("markets" not in x["analysis"] for x in scans)
            blocks = [opportunity_block(n, r) for n, r in enumerate(ranked[:30], 1)]
            return finished, scans, skipped, blocks

    try:
        finished, scans, skipped, blocks = await asyncio.to_thread(scan)
    except SQLAlchemyError:
        return await i.followup.send("⚠️ تعذر قراءة قاعدة البيانات؛ لا يمكن فحص الفرص الآن.")
    why = (" أخطاء المصادر: " + "؛ ".join(errors)) if errors else ""
    if not scans:
        return await i.followup.send("لا توجد مباريات قادمة متاحة من المصادر." + why + " جرّب /debugdata.")
    if not blocks:
        return await i.followup.send(f"لم أجد فرصة موثوقة: {skipped} مباراة بلا بيانات تاريخية كافية (النتائج المنتهية المخزنة: {finished}؛ يلزم 30+ للمنافسة و8+ لكل فريق). "
                                     "لا توجد حالياً نتائج تاريخية كافية من المصادر المضبوطة؛ راجع /debugdata لمعرفة أسباب رفض التواريخ الفعلية، أو فعّل FOOTBALL_DATA_API_KEY لنتائج الموسم. لن أخمّن." + why)
    note = f"{len(scans)} مباراة فُحصت · {skipped} استُبعدت لقلة البيانات · محرك إحصائي محلي، ليس ضماناً"
    await send_fixture_pages(i, blocks, note, title=title, per_page=3)


def register_commands(bot):
    HUNT_BOT["bot"] = bot

    @bot.tree.command(name="simulate", description="محاكاة 20 ألف نتيجة محتملة للمباراة")
    @app_commands.describe(fixture_id="رقم المباراة الظاهر في /today أو /tomorrow")
    async def simulate_cmd(i: discord.Interaction, fixture_id: app_commands.Range[int, 1, 2147483647]):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        try:
            with session_scope() as s:
                fixture = s.get(D.Fixture, fixture_id)
                if fixture is None:
                    return await i.followup.send("لم أجد هذه المباراة في قاعدة البيانات. استخدم /today أو /tomorrow لمعرفة رقم المباراة.")
                if fixture.status not in ("SCHEDULED", "TIMED"):
                    return await i.followup.send("المحاكاة متاحة للمباريات المجدولة فقط، وليست بديلاً عن بيانات المباراة المباشرة.")
                prediction = S.predict_fixture(s, fixture)
                if not prediction:
                    return await i.followup.send("لا توجد نتائج تاريخية كافية لبناء نموذج لهذه المباراة. لن أخمّن.")
                report = SIM.simulate_scorelines(prediction["matrix"], simulations=20000, seed=42)
                home = fixture.home_team.name
                away = fixture.away_team.name
                league = fixture.league.name if fixture.league else "منافسة غير محددة"
                lines = [
                    f"🎮 **Match Simulator — {home} × {away}**",
                    f"🏆 {league} · xG: {prediction['xg_home']:.2f} – {prediction['xg_away']:.2f}",
                    f"🧪 {report['simulations']:,} محاكاة من توزيع نموذج الأهداف (ليست نتائج فعلية).",
                    "",
                    "**احتمالات النتيجة:**",
                    f"• فوز {home}: {report['outcomes']['home']['exact']:.1%}",
                    f"• تعادل: {report['outcomes']['draw']['exact']:.1%}",
                    f"• فوز {away}: {report['outcomes']['away']['exact']:.1%}",
                    f"• الفريقان يسجلان: {report['btts_yes']['exact']:.1%}",
                    f"• أكثر من 2.5 هدف: {report['over_2_5']['exact']:.1%}",
                    "",
                    "**أكثر النتائج الدقيقة احتمالاً:**",
                ]
                for row in report["top_scores"]:
                    lines.append(f"• {row['score']} — احتمال النموذج {row['exact_probability']:.1%} · تكرار المحاكاة {row['simulated_probability']:.1%}")
                lines.append("\nالأرقام مشتقة من النتائج السابقة المتاحة ونموذج إحصائي؛ لا تمثل ضماناً أو نصيحة مراهنة.")
                await i.followup.send("\n".join(lines)[:3900])
        except SQLAlchemyError:
            await i.followup.send("⚠️ تعذرت قراءة بيانات المباراة. راجع /debugdata.")

    @bot.tree.command(name="teamdna", description="تحليل هوية الفريق وآخر 10 مباريات")
    @app_commands.describe(team="اسم الفريق كما يظهر في بيانات المباريات")
    async def team_dna_cmd(i: discord.Interaction, team: app_commands.Range[str, 2, 80]):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        try:
            with session_scope() as s:
                report = TD.analyze_team_dna(S.result_index(s), team, datetime.now(timezone.utc))
            if "insufficient" in report:
                return await i.followup.send("📊 " + report["insufficient"])
            lines = [
                f"🧬 **Team DNA — {report['team']}**",
                f"المباريات المحللة: {report['sample']} · آخر النتائج: {report['form']}",
                f"النقاط لكل مباراة: {report['ppg']:.2f}",
                f"الأهداف المسجلة: {report['goals_for']:.2f} · المستقبلة: {report['goals_against']:.2f} لكل مباراة",
                f"شباك نظيفة: {report['clean_sheet_rate']:.0%} · فشل بالتسجيل: {report['failed_to_score_rate']:.0%}",
            ]
            if report["home"]:
                lines.append(f"🏠 داخل الأرض: {report['home']['sample']} مباريات · {report['home']['ppg']:.2f} نقطة/مباراة · {report['home']['goals_for']:.2f} هدف مسجل")
            if report["away"]:
                lines.append(f"✈️ خارج الأرض: {report['away']['sample']} مباريات · {report['away']['ppg']:.2f} نقطة/مباراة · {report['away']['goals_for']:.2f} هدف مسجل")
            if report["trend"]:
                lines.append(f"📈 آخر 5 مقابل الـ5 السابقة: تغير النقاط/مباراة {report['trend']['ppg_delta']:+.2f} · تغير التسجيل {report['trend']['goals_for_delta']:+.2f}")
            lines.append("\nالمؤشرات وصفية من النتائج المحفوظة فقط؛ لا تتضمن إصابات أو تشكيلات أو xG غير متاح.")
            await i.followup.send("\n".join(lines)[:3900])
        except SQLAlchemyError:
            await i.followup.send("⚠️ تعذرت قراءة تاريخ الفريق. راجع /debugdata.")


    @bot.tree.command(name="ask", description="اسأل مساعد الذكاء الاصطناعي عن كرة القدم والتحليل")
    @app_commands.describe(question="اكتب سؤالك بالعربية")
    async def ask_ai(i: discord.Interaction, question: app_commands.Range[str, 1, 1000]):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        if not getattr(bot, "ai_router", None):
            bot.ai_router = AIRouter(ai_build(get_settings()), get_settings().ai_daily_request_budget)
        router = bot.ai_router
        if not router.configured():
            return await i.followup.send("⚠️ لا يوجد مزوّد ذكاء اصطناعي مضبوط حالياً. أضف مفتاحاً مجانياً مثل GEMINI_API_KEY أو GROQ_API_KEY أو OPENROUTER_API_KEY في Railway.")
        prompt = "أجب بالعربية. لا تخترع بيانات مباشرة أو إصابات أو تشكيلات أو أسعاراً. إذا كان السؤال يحتاج بيانات حية فاطلب استخدام أوامر المباريات. لا تقدم ضمانات للمراهنة.\n\nسؤال المستخدم: " + question
        result = await router.explain(prompt)
        if not result["text"]:
            return await i.followup.send("⚠️ لم ينجح أي مزوّد مجاني حالياً أو تم بلوغ حد الاستخدام. جرّب لاحقاً. " + "؛ ".join(result["errors"][:3]))
        await send_text(i, ("🧠 **المساعد الذكي** · " + "، ".join(result["providers"]) + "\n\n" + result["text"] + "\n\n" + WARNING["ar"]))
    @bot.tree.command(name="start", description="ابدأ استخدام منظومة Football Hunter AI")
    async def start(i: discord.Interaction):
        if not allowed(i):
            return await deny(i)
        await i.response.send_message("⚽ **Football Hunter AI**\nتحليل إحصائي واحتمالات وليست ضماناً للنتائج. الرهان يدوي وعلى مسؤوليتك. استخدم /help.")

    @bot.tree.command(name="help", description="عرض جميع أوامر Football Hunter AI ELITE")
    async def help_cmd(i: discord.Interaction):
        if not allowed(i):
            return await deny(i)
        embed = discord.Embed(
            title="📚 دليل أوامر Football Hunter AI ELITE",
            description="كل الأوامر المسجلة مع وصف ومثال. للتنقل التفاعلي استخدم `/menu`.",
            color=discord.Color.blurple(),
        )
        for cat in CATALOG:
            embed.add_field(name=cat.title, value=field_value(cat, detailed=len(cat.commands) <= 6), inline=False)
        embed.set_footer(text="الأسعار والبيانات حسب تغطية المصادر. لا توجد مراهنة آلية أو ضمان للربح.")
        await i.response.send_message(embed=embed)

    async def list_matches(i, offset=0, live=False):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        if not bot.providers:
            return await i.followup.send("⚠️ لم يُضبط مصدر المباريات. اضبط FOOTBALL_DATA_API_KEY ثم استخدم /debugdata.")
        now = datetime.now(timezone.utc)
        start, end = ((now - timedelta(days=1), now + timedelta(days=1)) if live
                      else S.amsterdam_day_bounds(now, offset))
        try:
            errors, retrieved = await bot.refresh_fixtures(start, end, live=live)
            with session_scope() as s:
                rows = S.fixtures_between(s, start, end)
                rows = [x for x in rows if (x.source, x.external_id) in retrieved]
                if live:
                    rows = [x for x in rows if x.status in S.LIVE_STATUSES]
                lines = fixture_lines(rows)
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت مزامنة قاعدة البيانات أو قراءتها. راجع إعداد DATABASE_URL وسجلات الخدمة.")
        note = "بعض المصادر فشلت: " + "؛ ".join(errors) if errors else "حسب تغطية المصادر المتاحة"
        if errors and not lines:
            return await i.followup.send("⚠️ تعذر التحقق من المباريات: " + "؛ ".join(errors))
        await send_fixture_pages(i, lines, note)

    @bot.tree.command(name="today", description="عرض مباريات اليوم")
    async def today(i: discord.Interaction): await list_matches(i, 0)

    @bot.tree.command(name="tomorrow", description="عرض مباريات الغد")
    async def tomorrow(i: discord.Interaction): await list_matches(i, 1)

    @bot.tree.command(name="live", description="عرض المباريات المباشرة")
    async def live(i: discord.Interaction):
        await list_matches(i, live=True)

    @bot.tree.command(name="analyze", description="تحليل مباراة باستخدام رقمها")
    async def analyze(i: discord.Interaction, fixture_id: int):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        with session_scope() as s:
            fx = s.get(D.Fixture, fixture_id)
            pred = S.predict_fixture(s, fx) if fx else None
            if not fx:
                result = "لم أجد المباراة. استخدم /today."
            elif not pred:
                result = "البيانات التاريخية غير كافية. لن أخمّن."
            else:
                S.store_predictions(s, fx, pred)
                audit = agents.review_prediction(pred, len(S.finished_results(s, fx.league_id, as_of=fx.kickoff)), age_hours(fx.fetched_at))
                lines = [fixture_line(fx), f"xG {pred['xg_home']:.2f} - {pred['xg_away']:.2f} · {MODEL_VERSION}",
                         f"🧠 **مراجعة المساعدين الإحصائيين:** {audit['score']}/100 · جودة الأدلة {audit['label']}"]
                lines.extend(f"• {finding}" for finding in audit["findings"])
                for market, selections in pred["markets"].items():
                    lines.append("**"+market+"**: "+" | ".join(f"{k} {v:.0%} (fair {fair_odds(v):.2f})" for k,v in selections.items()))
                lines.append(WARNING["ar"])
                result = "\n".join(lines)
        await send_text(i, result)

    @bot.tree.command(name="ticket", description="إنشاء بطاقة إحصائية مع بديل عند غياب الأسعار")
    @app_commands.choices(risk=[app_commands.Choice(name="منخفض",value="low"),app_commands.Choice(name="متوسط",value="medium"),app_commands.Choice(name="مرتفع",value="high")])
    async def ticket(i: discord.Interaction, risk: app_commands.Choice[str], size: app_commands.Range[int,1,10]=3):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        refresh_errors = await refresh_betting_inputs(bot)
        def work():
            # Runs in a worker thread so model fitting and DB scans do not block the Discord event loop.
            with session_scope() as s:
                candidates = S.build_candidates(s, get_settings().max_data_age_hours)
                tickets = T.generate(candidates, risk.value, size, get_settings().max_data_age_hours)
                if tickets:
                    tk = tickets[0]
                    lines = [f"🎟️ **بطاقة Football Hunter — مستوى المخاطرة: {risk.name}**"]
                    for c in tk["legs"]:
                        lines.append(f"• {c.match} — {c.market}/{c.selection} بسعر {c.odds:.2f} · احتمال {c.prob:.0%} · قيمة متوقعة {c.ev:+.1%}")
                    lines += [f"السعر الإجمالي {tk['odds']:.2f} · الاحتمال الإحصائي التحفظي {tk['prob']:.1%}", WARNING["ar"]]
                    result = "\n".join(lines)
                else:
                    scans = S.scan_opportunities(s, days=3)
                    shortlist = statistical_card(scans, size)
                    if shortlist:
                        lines = ["📊 **بطاقة مراقبة إحصائية — ليست قسيمة مراهنة**",
                                 "لم تتوفر أسعار حديثة/بيانات كافية لبناء قسيمة محسوبة. هذه قائمة بحث فقط؛ لا يوجد سعر أو قيمة متوقعة مؤكدة."]
                        for n, item in enumerate(shortlist, 1):
                            fx, market = item["fixture"], item["market"]
                            lo, hi = market["interval"]
                            lines.append(f"**{n}. {fx.home_team.name} × {fx.away_team.name}** · {market['label']} · احتمال {market['probability']:.0%} (نطاق {lo:.0%}–{hi:.0%}) · الجودة {market['overall']}/100 · عينة {market['sample']}")
                        lines.append("تحقق من PINNFEED_KEY للحصول على الأسعار وحساب القيمة المتوقعة. " + WARNING["ar"])
                        result = "\n".join(lines)
                    else:
                        reasons = [x["analysis"].get("insufficient") for x in scans if x["analysis"].get("insufficient")]
                        finished = s.query(D.Fixture).filter(D.Fixture.status == "FINISHED",
                                  D.Fixture.home_goals.is_not(None), D.Fixture.away_goals.is_not(None)).count()
                        result = ("⚠️ **لم أستطع إنشاء بطاقة موثوقة بعد.** لا توجد بيانات كافية؛ لا توجد مباريات اجتازت شروط العينة الإحصائية. "
                                  f"النتائج المكتملة المخزنة: {finished}. "
                                  + ("أبرز سبب: " + reasons[0] + " " if reasons else "")
                                  + "تحقق من /debugdata ومن تفعيل FOOTBALL_DATA_API_KEY لبناء سجل النتائج. لن أخمّن.")
            return result

        try:
            result = await asyncio.to_thread(work)
        except SQLAlchemyError:
            result = "⚠️ تعذرت قراءة قاعدة البيانات أثناء إنشاء البطاقة. راجع /debugdata."
        if refresh_errors:
            result += "\n\n🛰️ حالة التحديث: " + "؛ ".join(refresh_errors[:3])
        await send_text(i, result)

    @bot.tree.command(name="valuebets", description="البحث عن قيمة متوقعة مع قائمة مراقبة عند غياب الأسعار")
    async def valuebets(i: discord.Interaction):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        refresh_errors = await refresh_betting_inputs(bot)
        def work():
            # Runs in a worker thread so model fitting and DB scans do not block the Discord event loop.
            with session_scope() as s:
                cs = S.build_candidates(s, get_settings().max_data_age_hours)
                vals = sorted((c for c in cs if c.conservative_ev >= .03),
                              key=lambda c: (c.conservative_ev, c.market_edge or -1.0), reverse=True)[:10]
                if vals:
                    result = "\n".join(
                        f"• {c.match}: {c.market}/{c.selection} بسعر {c.odds:.2f}"
                        f" · أفضل سعر من {c.odds_source or 'المصدر'} · احتمال النموذج {c.prob:.0%}"
                        f" · EV تحفظي {c.conservative_ev:+.1%}"
                        + (f" · فرق عن السوق {c.market_edge:+.1%}" if c.market_edge is not None else "")
                        + (f" · حركة السعر {c.movement_pct:+.1f}%" if c.movement_pct is not None else "")
                        + f" · عمر البيانات {c.data_age_hours:.1f}س"
                        for c in vals)
                else:
                    scans = S.scan_opportunities(s, days=3)
                    shortlist = statistical_card(scans, 5)
                    if shortlist:
                        lines = ["لا توجد حالياً فرص قيمة مؤكدة بأسعار حديثة. هذه **قائمة مراقبة إحصائية وليست Value Bets**:"]
                        for item in shortlist:
                            fx, market = item["fixture"], item["market"]
                            lines.append(f"• {fx.home_team.name} × {fx.away_team.name}: {market['label']} · احتمال {market['probability']:.0%} · جودة {market['overall']}/100 — لا يوجد سعر موثوق لحساب EV.")
                        result = "\n".join(lines)
                    else:
                        reasons = [x["analysis"].get("insufficient") for x in scans if x["analysis"].get("insufficient")]
                        result = ("لا توجد فرص قيمة ولا قائمة مراقبة قابلة للتحليل؛ بيانات النتائج السابقة غير كافية. "
                                  + (("أبرز سبب: " + reasons[0] + " ") if reasons else "")
                                  + "راجع /debugdata وتأكد من مصادر النتائج والأسعار. لن أخمّن.")
            return result

        try:
            result = await asyncio.to_thread(work)
        except SQLAlchemyError:
            result = "⚠️ تعذرت قراءة قاعدة البيانات أثناء فحص القيمة. راجع /debugdata."
        if refresh_errors:
            result += "\n\n🛰️ حالة التحديث: " + "؛ ".join(refresh_errors[:3])
        await send_text(i, (result+"\n"+WARNING["ar"]))

    @bot.tree.command(name="highestprobability", description="أفضل 10 اختيارات حسب الاحتمال التحفظي وجودة البيانات")
    async def highest_probability_cmd(i: discord.Interaction, league: str | None = None):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        refresh_errors = await refresh_betting_inputs(bot, days=3)
        def work():
            # Runs in a worker thread so model fitting and DB scans do not block the Discord event loop.
            with session_scope() as s:
                scans = S.scan_opportunities(s, days=3, league=league)
                picks = R.highest_probability(scans, limit=10)
                lines = ["🏆 **أعلى 10 احتمالات نجاح — Highest Probability**",
                         "الترتيب حسب الحد الأدنى التقديري للاحتمال مع فلترة موثوقية البيانات؛ ليست ضماناً."]
                for n, item in enumerate(picks, 1):
                    fx, market, analysis = item["fixture"], item["market"], item["analysis"]
                    ko = fx.kickoff if fx.kickoff.tzinfo else fx.kickoff.replace(tzinfo=timezone.utc)
                    lo, hi = market["interval"]
                    lines.append(
                        f"**{n}. {fx.home_team.name} × {fx.away_team.name}**"
                        f" · {fx.league.name if fx.league else 'دوري غير محدد'}"
                        f" · {ko.astimezone(S.AMSTERDAM):%d/%m %H:%M}"
                        f"\n   {market['label']} · الاحتمال {market['probability']:.0%}"
                        f" · الحد التحفظي {item['conservative_probability']:.0%}"
                        f" · النطاق {lo:.0%}–{hi:.0%}"
                        f"\n   موثوقية البيانات {analysis['reliability']}/100"
                        f" · الثقة {market['confidence']} · العينة {market['sample']}"
                    )
                if not picks:
                    lines.append("لم تتأهل أي مباراة للشروط الدنيا (موثوقية 55/100، عينة 16 ملاحظة، واحتمال 55% على الأقل). لن أملأ القائمة بتوقعات ضعيفة.")
                else:
                    lines.append(f"\nعدد الاختيارات المؤهلة: {len(picks)} من أصل {len(scans)} مباراة مفحوصة.")
                result = "\n".join(lines)
            return result

        try:
            result = await asyncio.to_thread(work)
        except SQLAlchemyError:
            result = "⚠️ تعذرت قراءة قاعدة البيانات أثناء ترتيب أعلى الاحتمالات. راجع /debugdata."
        if refresh_errors:
            result += "\n\n🛰️ تحديث المصادر: " + "؛ ".join(refresh_errors[:3])
        await send_text(i, (result + "\n" + WARNING["ar"]))

    @bot.tree.command(name="bestvalue", description="أفضل 10 فرص قيمة بأسعار حديثة وEV تحفظي موجب")
    async def best_value_cmd(i: discord.Interaction, league: str | None = None):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        refresh_errors = await refresh_betting_inputs(bot, days=3)
        def work():
            # Runs in a worker thread so model fitting and DB scans do not block the Discord event loop.
            with session_scope() as s:
                candidates = S.build_candidates(s, get_settings().max_data_age_hours)
                if league:
                    candidates = [c for c in candidates if league.casefold() in c.league.casefold()]
                picks = R.best_value(
                    candidates, limit=10,
                    max_age_hours=get_settings().max_data_age_hours,
                )
                lines = ["💎 **أفضل 10 فرص قيمة — Best Value**",
                         "هذه القائمة منفصلة عن أعلى الاحتمالات؛ لا تعرض إلا أسعاراً حقيقية حديثة وEV تحفظياً لا يقل عن +3%."]
                for n, c in enumerate(picks, 1):
                    edge = f" · فرق عن متوسط السوق {c.market_edge:+.1%}" if c.market_edge is not None else ""
                    lines.append(
                        f"**{n}. {c.match}** · {c.league or 'دوري غير محدد'}"
                        f"\n   {c.market}/{c.selection} @ **{c.odds:.2f}** · {c.odds_source or 'مصدر غير محدد'}"
                        f"\n   احتمال النموذج {c.prob:.0%} · EV تحفظي **{c.conservative_ev:+.1%}**"
                        f"{edge} · عمر السعر/البيانات {c.data_age_hours:.1f} ساعة"
                    )
                if not picks:
                    lines.append("لا توجد حالياً 10 فرص (أو أي فرصة) تستوفي شروط القيمة: سعر فعلي حديث، بيانات صالحة، وEV تحفظي +3% على الأقل. لن أختلق أسعاراً أو أضيف اختيارات ضعيفة.")
                else:
                    lines.append(f"\nعدد الفرص المؤهلة: {len(picks)}. تم اختيار أفضل سعر لكل مباراة لتجنب تكرار نفس المباراة.")
                result = "\n".join(lines)
            return result

        try:
            result = await asyncio.to_thread(work)
        except SQLAlchemyError:
            result = "⚠️ تعذرت قراءة قاعدة البيانات أثناء فحص القيمة. راجع /debugdata."
        if refresh_errors:
            result += "\n\n🛰️ تحديث المصادر: " + "؛ ".join(refresh_errors[:3])
        await send_text(i, (result + "\n" + WARNING["ar"]))

    @bot.tree.command(name="smartbuilder", description="بناء أفضل بطاقة ذكية حسب المخاطرة والأسواق والمدة")
    @app_commands.choices(
        risk=[
            app_commands.Choice(name="منخفض", value="low"),
            app_commands.Choice(name="متوسط", value="medium"),
            app_commands.Choice(name="مرتفع", value="high"),
        ],
        market_group=[
            app_commands.Choice(name="كل الأسواق المتاحة", value="all"),
            app_commands.Choice(name="فوز/تعادل/خسارة", value="1X2"),
            app_commands.Choice(name="الأهداف أكثر/أقل", value="totals"),
        ],
    )
    @app_commands.describe(
        risk="مستوى المخاطرة ومعايير قبول الاختيارات",
        size="عدد المباريات المختلفة في البطاقة",
        days="افحص المباريات خلال الأيام القادمة (1 إلى 3)",
        market_group="نوع الأسواق التي تريد تضمينها",
    )
    async def smartbuilder(
        i: discord.Interaction,
        risk: app_commands.Choice[str],
        size: app_commands.Range[int, 1, 8] = 3,
        days: app_commands.Range[int, 1, 3] = 3,
        market_group: app_commands.Choice[str] | None = None,
    ):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        refresh_errors = await refresh_betting_inputs(bot, days=days)
        try:
            now = datetime.now(timezone.utc)
            with session_scope() as s:
                fixtures = S.fixtures_between(s, now, now + timedelta(days=days))
                fixture_ids = {fx.id for fx in fixtures if fx.status in ("SCHEDULED", "TIMED")}
                candidates = [
                    candidate for candidate in S.build_candidates(s, get_settings().max_data_age_hours)
                    if candidate.fixture_id in fixture_ids
                ]
                selected_group = market_group.value if market_group else "all"
                if selected_group == "1X2":
                    candidates = [candidate for candidate in candidates if candidate.market == "1X2"]
                elif selected_group == "totals":
                    candidates = [candidate for candidate in candidates if candidate.market.startswith("OU")]
                tickets = T.generate(
                    candidates, risk.value, size,
                    get_settings().max_data_age_hours, top=3,
                )
                if tickets:
                    lines = [
                        f"🧠 **Smart Builder — {risk.name}**",
                        f"الفترة: {days} يوم · الأسواق: {selected_group} · عدد المباريات: {size}",
                        "كل بطاقة تستخدم مباريات مختلفة وأسعاراً حديثة فقط.",
                    ]
                    for number, built in enumerate(tickets, 1):
                        lines.append(
                            f"\n**الخيار {number}** · إجمالي السعر {built['odds']:.2f}"
                            f" · الاحتمال التحفظي {built['prob']:.1%} · EV تقديري {built['ev']:+.1%}"
                        )
                        for leg in built["legs"]:
                            lines.append(
                                f"• {leg.match} — {leg.market}/{leg.selection} @ {leg.odds:.2f}"
                                f" · {leg.odds_source or 'مصدر غير محدد'} · احتمال {leg.prob:.0%}"
                                f" · EV تحفظي {leg.conservative_ev:+.1%}"
                            )
                    lines.append(WARNING["ar"])
                    result = "\n".join(lines)
                else:
                    scans = S.scan_opportunities(s, days=days)
                    shortlist = statistical_card(scans, min(size, 5))
                    if shortlist:
                        lines = [
                            "📊 **Smart Builder — قائمة مراقبة فقط**",
                            "لم تتوفر أسعار حديثة أو اختيارات كافية لبطاقة مسعّرة. هذه ليست قسيمة مراهنة ولا Value Bets.",
                        ]
                        for n, item in enumerate(shortlist, 1):
                            fx, market = item["fixture"], item["market"]
                            lo, hi = market["interval"]
                            lines.append(
                                f"**{n}. {fx.home_team.name} × {fx.away_team.name}**"
                                f" · {market['label']} · احتمال {market['probability']:.0%}"
                                f" (نطاق {lo:.0%}–{hi:.0%}) · الجودة {market['overall']}/100"
                            )
                        lines.append("لا يتم اختراع أسعار عند غياب مزود الأسعار. " + WARNING["ar"])
                        result = "\n".join(lines)
                    else:
                        result = (
                            "⚠️ لم أجد بيانات كافية لبناء بطاقة موثوقة ضمن الفترة والأسواق المحددة. "
                            "تحقق من /sources و/debugdata، وتأكد من توفر نتائج تاريخية وأسعار حديثة. لن أخمّن."
                        )
        except SQLAlchemyError:
            result = "⚠️ تعذرت قراءة قاعدة البيانات أثناء Smart Builder. راجع /debugdata."
        if refresh_errors:
            result += "\n\n🛰️ حالة المصادر: " + "؛ ".join(refresh_errors[:3])
        await send_text(i, (result + "\n" + WARNING["ar"]))

    @bot.tree.command(name="history", description="عرض سجل التذاكر والاختيارات المحفوظة")
    async def history(i: discord.Interaction):
        if not allowed(i):
            return await deny(i)
        with session_scope() as s:
            u=S.get_user(s,i.user.id,"ar")
            rows=s.query(D.HistoricalBet).filter_by(user_id=u.id).order_by(D.HistoricalBet.id.desc()).limit(12).all()
            result="\n".join(f"• {b.home_team or '?'} - {b.away_team or '?'} | {b.market or '?'} {b.selection or '?'} @{b.odds or '?'} | {b.result or '?'}" for b in rows) or "لا يوجد سجل بعد."
        await i.response.send_message(result[:1900],ephemeral=True)

    @bot.tree.command(name="performance", description="عرض مؤشرات الأداء التاريخية")
    async def performance(i: discord.Interaction):
        if not allowed(i):
            return await deny(i)
        with session_scope() as s:
            u=S.get_user(s,i.user.id,"ar")
            o=personal.analyse(S.user_bets(s,u))["overall"]
            result=(f"عدد الرهانات {o['bets']} · نسبة الفوز {o['win_rate']:.1%} · العائد على الاستثمار {o['roi']:+.1%}" if o["bets"] and o["win_rate"] is not None else "لا توجد بيانات أداء محسومة كافية.")
        await i.response.send_message(result+"\n"+WARNING["ar"],ephemeral=True)

    @bot.tree.command(name="upload", description="قراءة صورة تذكرة قديمة واستخراج الاختيارات")
    async def upload(i: discord.Interaction, image: discord.Attachment):
        if not allowed(i):
            return await deny(i)
        if image.size>15_000_000 or not (image.content_type or "").startswith("image/"):
            return await i.response.send_message("أرسل صورة أقل من 15MB.",ephemeral=True)
        await i.response.defer(ephemeral=True,thinking=True)
        import cv2
        import numpy as np
        import hashlib
        raw=await image.read()
        frame=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
        if frame is None:
            return await i.followup.send("تعذر قراءة الصورة.")
        try:
            text,conf=ocr.run_ocr(frame)
            parsed=ocr.parse_ticket(text,conf,get_settings().ocr_min_confidence)
        except RuntimeError:
            return await i.followup.send("محرك OCR غير متوفر.")
        digest=hashlib.sha256(raw).hexdigest()
        os.makedirs(os.getenv("UPLOAD_DIR","uploads"),exist_ok=True)
        path=os.path.join(os.getenv("UPLOAD_DIR","uploads"),digest+".jpg")
        with open(path,"wb") as f:
            f.write(raw)
        with session_scope() as s:
            u=S.get_user(s,i.user.id,"ar")
            ui=s.query(D.UploadedImage).filter_by(user_id=u.id,sha256=digest).first() or D.UploadedImage(user_id=u.id,sha256=digest,path=path,ocr_text=text,ocr_confidence=conf)
            s.add(ui)
            s.flush()
            et=D.ExtractedTicket(user_id=u.id,image_id=ui.id,confidence=conf,verification="extracted",
                data={"stake":parsed.stake,"payout":parsed.payout,"total_odds":parsed.total_odds,"status":parsed.status,
                      "bets":[b.__dict__ for b in parsed.bets]})
            s.add(et)
            s.flush()
            tid=et.id
        preview="\n".join(f"• {b.home_team or '?'} - {b.away_team or '?'} | {b.market or '?'} {b.selection or '?'} @{b.odds or '?'}" for b in parsed.bets) or "لم أستخرج اختيارات واضحة."
        view=discord.ui.View(timeout=900)
        async def confirm(btn_i):
            if btn_i.user.id!=i.user.id:
                return await btn_i.response.send_message("هذه المراجعة ليست لك.",ephemeral=True)
            with session_scope() as s:
                u=S.get_user(s,i.user.id,"ar")
                et=s.get(D.ExtractedTicket,tid)
                if et and et.verification=="extracted":
                    bets=et.data.get("bets",[])
                    for b in bets:
                        s.add(D.HistoricalBet(user_id=u.id,ticket_id=et.id,home_team=b.get("home_team"),away_team=b.get("away_team"),market=b.get("market"),selection=b.get("selection"),odds=b.get("odds"),stake=et.data.get("stake") if len(bets)==1 else None,result=b.get("result") or et.data.get("status") or "pending",is_accumulator=len(bets)>1,verification="confirmed"))
                    et.verification="confirmed"
            await btn_i.response.edit_message(content="✅ تم حفظ البيانات التي راجعتها. استخدم /lossreview لمراجعة أنماط الخسائر.",view=None)
        async def discard(btn_i):
            if btn_i.user.id!=i.user.id:
                return await btn_i.response.send_message("هذه المراجعة ليست لك.",ephemeral=True)
            await btn_i.response.edit_message(content="تم تجاهل الصورة.",view=None)
        yes=discord.ui.Button(label="تأكيد الحفظ",style=discord.ButtonStyle.success)
        no=discord.ui.Button(label="تجاهل الصورة")
        yes.callback=confirm
        no.callback=discard
        view.add_item(yes)
        view.add_item(no)
        await i.followup.send(f"📸 **قراءة التذكرة**\nدقة قراءة النص: {conf:.0f}%\n{preview}\n\nراجع كل مباراة والسعر والاختيار قبل الحفظ. هذه قراءة OCR وليست تحققاً من نتيجة المباراة.",view=view)


    @bot.tree.command(name="menu", description="القائمة الرئيسية التفاعلية لكل الخدمات")
    async def menu(i: discord.Interaction):
        if not allowed(i):
            return await deny(i)
        embed = menu_embed()
        view = discord.ui.View(timeout=600)
        select = discord.ui.Select(
            placeholder="اختر قسماً لعرض أدواته بالتفصيل",
            options=[discord.SelectOption(label=c.title[:100], value=c.key, description=c.summary[:100]) for c in CATALOG],
        )

        async def choose(interaction):
            if interaction.user.id != i.user.id:
                return await interaction.response.send_message("هذه القائمة ليست لك؛ استخدم /menu.", ephemeral=True)
            cat = catalog_category(select.values[0])
            detail = discord.Embed(title=cat.title, description=cat.summary, color=discord.Color.gold())
            detail.add_field(name="الأدوات", value=field_value(cat, detailed=True), inline=False)
            detail.set_footer(text="اكتب / ثم اسم الأمر لتشغيله.")
            await interaction.response.edit_message(embed=detail, view=view)

        select.callback = choose
        view.add_item(select)
        await i.response.send_message(embed=embed, view=view)

    @bot.tree.command(name="sources", description="فحص إعدادات مصادر البيانات وحالتها")
    async def sources(i: discord.Interaction):
        if not allowed(i):
            return await deny(i)
        settings = get_settings()

        def state(flag, label_on="🔑 مضبوط", label_off="⚪ غير مضبوط"):
            return label_on if flag else label_off

        lines = [
            "🛰️ **حالة مصادر Football Hunter AI**",
            "**المباريات والنتائج**",
            f"• football-data.org: {state(settings.football_data_api_key)}",
            f"• football-data.co.uk (مجاني، نتائج موسمين + أسعار إغلاق): {state(settings.football_data_uk_enabled, '🟢 مفعل', '⚪ معطل')}",
            "**الأسعار والسوق**",
            f"• PinnFeed (خط Pinnacle الحاد): {state(settings.pinnfeed_key)}",
            f"• The Odds API (عشرات الشركات): {state(settings.odds_api_key)}",
            f"• OddsPapi (أكثر من 300 شركة، 250 طلب/شهر مجاناً): {state(settings.oddspapi_key)}",
            f"• football-data.co.uk (Pinnacle/Bet365/متوسط السوق): {state(settings.football_data_uk_enabled, '🟢 مفعل', '⚪ معطل')}",
            "**نماذج وأخبار خارجية**",
            f"• ClubElo (تصنيف مستقل): {state(settings.clubelo_enabled, '🟢 مفعل', '⚪ معطل')}",
            f"• أخبار RSS (إصابات/إيقافات/تشكيلات): {state(settings.news_enabled, '🟢 مفعل', '⚪ معطل')}",
            f"• المستخرج الذكي للمواقع: {state(settings.web_extract_enabled, '🟢 مفعل للمشرفين', '⚪ معطل')}",
            "",
            f"• حد عمر البيانات للتحليل: {settings.max_data_age_hours} ساعة · تحديث الأسعار كل {settings.odds_refresh_minutes} دقيقة",
            "• استخدم /debugdata لعرض آخر نتيجة اتصال ومزامنة.",
            "\n⚠️ تفعيل المصدر لا يعني أن كل دوري أو نوع بيانات متاح في اشتراكك؛ اعتمد على رسالة المزوّد الفعلية.",
        ]
        await i.response.send_message("\n".join(lines)[:1990], ephemeral=True)

    @bot.tree.command(name="debugdata", description="تشخيص مصادر المباريات والمزامنة دون إظهار المفاتيح")
    async def debugdata(i: discord.Interaction):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(ephemeral=True, thinking=True)
        now = datetime.now(timezone.utc)
        today_start, today_end = S.amsterdam_day_bounds(now)
        tomorrow_start, tomorrow_end = S.amsterdam_day_bounds(now, 1)
        try:
            with session_scope() as s:
                total = s.scalar(select(func.count()).select_from(D.Fixture))
                today_count = len(S.fixtures_between(s, today_start, today_end))
                tomorrow_count = len(S.fixtures_between(s, tomorrow_start, tomorrow_end))
                live_count = sum(x.status in S.LIVE_STATUSES for x in
                                 S.fixtures_between(s, now - timedelta(days=1), now + timedelta(days=1)))
                sources = {x.name: x for x in s.scalars(select(D.DataSource))}
                lines = ["🛰️ **تشخيص البيانات**", "المصادر المضبوطة: " +
                         (", ".join(p.name for p in bot.providers) if bot.providers else "لا يوجد")]

                def add_source_health(target, ds):
                    if not ds:
                        target.append("  حالة المزامنة: لا توجد سجلات بعد")
                        return
                    status_labels = {
                        "success": "🟢 نجح",
                        "success_empty": "🟡 نجح دون مباريات",
                        "failure": "🔴 فشل",
                    }
                    status = status_labels.get(ds.last_status, "⚪ غير معروف")
                    attempt = ds.last_attempt_at.isoformat(timespec="seconds") if ds.last_attempt_at else "غير معروفة"
                    success = ds.last_success_at.isoformat(timespec="seconds") if ds.last_success_at else "غير معروف"
                    count = str(ds.last_fixture_count) if ds.last_fixture_count is not None else "غير معروف"
                    target.append(f"  نتيجة آخر مزامنة: {status}")
                    target.append(f"  آخر محاولة: {attempt}")
                    target.append(f"  مباريات آخر محاولة: {count}")
                    target.append(f"  آخر مزامنة ناجحة: {success}")

                for p in bot.providers:
                    ds = sources.get(p.name)
                    state = "فشل آخر اتصال" if p.last_error else ("اتصال ناجح" if p.last_success_at else "لم يُختبر بعد")
                    lines.append(f"• {p.name}: {state}؛ آخر استجابة ناجحة: {p.last_success_at or 'غير معروفة'}")
                    add_source_health(lines, ds)
                    last_error = (ds.last_error[:180] if ds and ds.last_error
                                  else p.last_error[:180] if p.last_error else "لا يوجد")
                    lines.append(f"  آخر خطأ مزامنة: {last_error}")
                    quota = getattr(p, "quota_status", None)
                    if quota:
                        used = quota.get("requests_today", 0)
                        limit = quota.get("daily_limit")
                        remaining = quota.get("daily_remaining")
                        budget_text = f"{used} طلب اليوم"
                        if limit is not None:
                            budget_text += f" / حد {limit}"
                        if remaining is not None:
                            budget_text += f" / متبقٍ حسب المزوّد {remaining}"
                        lines.append(f"  الحصة اليومية: {budget_text}")
                    else:
                        lines.append("  الحصة: لا تتوفر بيانات حصة يومية من هذا المصدر")
                for p in getattr(bot, "odds_providers", None) or []:
                    if p in bot.providers:
                        continue
                    ds = sources.get(p.name)
                    state = "فشل آخر اتصال" if p.last_error else ("اتصال ناجح" if p.last_success_at else "لم يُختبر بعد")
                    extra = f"؛ أحداث غير مطابقة: {p.last_unmatched}" if getattr(p, "last_unmatched", None) else ""
                    sample = getattr(p, "last_unmatched_names", None)
                    if sample:
                        extra += "\n    عيّنة مما لم يُطابَق (دوري خارج التغطية أو اسم مكتوب بشكل آخر):\n      " \
                                 + "\n      ".join(sample[:6])
                    lines.append(f"• أسعار {p.name}: {state}{extra}")
                    add_source_health(lines, ds)
                    quota = getattr(p, "quota_status", None)
                    if quota and quota.get("daily_remaining") is not None:
                        lines.append(f"  الرصيد المتبقي حسب المزوّد: {quota['daily_remaining']}")
                    if ds and ds.last_error:
                        lines.append(f"  آخر خطأ: {ds.last_error[:160]}")
                odds_rows = s.scalar(select(func.count()).select_from(D.OddsHistory)) or 0
                signals = s.scalar(select(func.count()).select_from(D.ExternalSignal)) or 0
                lines.append(f"سجلات الأسعار: {odds_rows} · إشارات النماذج الخارجية: {signals}")
                last = max(bot.last_window_sync.values(), key=lambda x: x["at"], default=None)
                lines += [f"آخر طلب مباريات: {last['at']}؛ المسترجع: {last['count']}" if last else "آخر طلب مباريات: لم يُنفّذ في هذه الجلسة",
                          f"سجلات قاعدة البيانات: {total}؛ اليوم: {today_count}؛ الغد: {tomorrow_count}؛ المباشرة المسجلة: {live_count}",
                          "الأعداد من قاعدة البيانات وقد تشمل بيانات قديمة أو مكررة. تغطية الدوريات حسب خطة كل مصدر."]
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت قراءة قاعدة البيانات. راجع إعداد DATABASE_URL وسجلات الخدمة.", ephemeral=True)
        await i.followup.send("\n".join(lines)[:1900], ephemeral=True)

    @bot.tree.command(name="refresh", description="تحديث مباريات اليوم والغد والمباريات المباشرة للمصرح لهم")
    async def refresh(i: discord.Interaction):
        raw = os.getenv("DISCORD_ALLOWED_USER_IDS", "")
        ids = {int(x.strip()) for x in raw.split(",") if x.strip().isdigit()}
        if i.user.id not in ids:
            return await i.response.send_message("🔒 التحديث اليدوي متاح فقط للأرقام المحددة في DISCORD_ALLOWED_USER_IDS.", ephemeral=True)
        await i.response.defer(ephemeral=True, thinking=True)
        if not bot.providers:
            return await i.followup.send("⚠️ لم يُضبط أي مصدر للمباريات.", ephemeral=True)
        now = datetime.now(timezone.utc)
        windows = [(*S.amsterdam_day_bounds(now), False), (*S.amsterdam_day_bounds(now, 1), False),
                   (now - timedelta(days=1), now + timedelta(days=1), True)]
        lines = []
        try:
            for label, (start, end, live) in zip(("اليوم", "الغد", "المباشرة"), windows):
                errors, retrieved = await bot.refresh_fixtures(start, end, live=live)
                lines.append(f"• {label}: {len(retrieved)} سجل مسترجع" +
                             ("؛ " + "؛ ".join(errors) if errors else ""))
        except SQLAlchemyError:
            return await i.followup.send("⚠️ فشلت مزامنة قاعدة البيانات. راجع DATABASE_URL.", ephemeral=True)
        await i.followup.send("🔄 **نتيجة التحديث**\n" + "\n".join(lines), ephemeral=True)


    MARKET_CHOICES = [app_commands.Choice(name=m.label, value=k) for k, m in O.MARKETS.items()]

    @bot.tree.command(name="hunter", description="فحص كل المباريات القادمة وترتيب أفضل الفرص الإحصائية")
    @app_commands.choices(market=MARKET_CHOICES)
    async def hunter(i: discord.Interaction, market: app_commands.Choice[str] | None = None, league: str | None = None):
        await hunt(i, market.value if market else None, league)

    @bot.tree.command(name="drawhunter", description="صائد التعادل: مباريات بنمط تعادل مرتفع إحصائياً")
    async def drawhunter(i: discord.Interaction, league: str | None = None):
        await hunt(i, "draw", league, title="🤝 صائد التعادل")

    @bot.tree.command(name="goalshunter", description="صائد الأهداف: أكثر/أقل وتسجيل الفريقين")
    @app_commands.choices(market=[c for c in MARKET_CHOICES if c.value != "draw"])
    async def goalshunter(i: discord.Interaction, market: app_commands.Choice[str] | None = None, league: str | None = None):
        if not allowed(i):
            return await deny(i)
        await hunt(i, market.value if market else "over25", league, title="⚽ صائد الأهداف")

    @bot.tree.command(name="topopportunities", description="أقوى الفرص مع الأسباب والمخاطر (ليست ضماناً)")
    async def topopportunities(i: discord.Interaction, league: str | None = None):
        await hunt(i, None, league, days=2, title="🏅 أقوى الفرص")

    @bot.tree.command(name="agents", description="تقرير الوكلاء الإحصائيين لمباراة")
    async def agents_cmd(i: discord.Interaction, fixture_id: int, use_ai: bool = False):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        with session_scope() as s:
            fx = s.get(D.Fixture, fixture_id)
            if not fx:
                return await i.followup.send("لم أجد المباراة. استخدم /today.")
            scan = [x for x in S.scan_opportunities(s, days=30) if x["fixture"].id == fx.id]
            report = O.agents_report(scan[0]["analysis"]) if scan else [{"name": "—", "kind": "", "lines": ["المباراة ليست قادمة أو غير مجدولة."]}]
        embed = discord.Embed(title="🧠 تقرير الوكلاء", color=discord.Color.gold())
        for a in report[:8]:
            embed.add_field(name=f"{a['name']} ({a['kind']})"[:256], value="\n".join(f"• {x}" for x in a["lines"])[:1024], inline=False)
        footer = "كل الوكلاء دوال إحصائية محلية وليسوا نماذج ذكاء اصطناعي خارجية. ليست ضماناً."
        if use_ai:
            router = getattr(bot, "ai_router", None)
            if router is None:
                router = bot.ai_router = AIRouter(ai_build(get_settings()), get_settings().ai_daily_request_budget)
            text = "\n".join(f"{a['name']}: " + " | ".join(a["lines"]) for a in report)
            out = await router.explain(text[:6000])
            if out["text"]:
                embed.add_field(name="💬 شرح مساعد خارجي (اختياري)", value=out["text"][:1024], inline=False)
                footer += " · المزوّد الخارجي: " + "، ".join(out["providers"]) + (" (من الذاكرة المؤقتة)" if out["cached"] else "")
            else:
                footer += " · لم يتوفر مزوّد ذكاء اصطناعي خارجي؛ التقرير من المحرك الإحصائي المحلي فقط."
        embed.set_footer(text=footer[:2048])
        await i.followup.send(embed=embed)

    @bot.tree.command(name="backtest", description="اختبار رجعي لدقة المحرك الإحصائي على نتائج سابقة")
    async def backtest_cmd(i: discord.Interaction):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        with session_scope() as s:
            results = S.result_index(s).results
            stored_closing = S.closing_odds_index(s)
        # Bets at pre-closing prices; Pinnacle's close (or the stored closing prices) only for CLV.
        from football_hunter.analytics.history_prices import for_results
        bet_odds, closing, _errors = await for_results(results)
        rep = backtest(results, bet_odds=bet_odds or None, closing_odds=closing or stored_closing)
        if "insufficient" in rep:
            return await i.followup.send("⚠️ " + rep["insufficient"])
        o = rep["overall"]
        embed = discord.Embed(title="📈 الاختبار الرجعي", color=discord.Color.teal())
        embed.add_field(name="الإجمالي", value=f"عينة {o['n']} · Brier {o['brier']:.3f} (الأساس {o['brier_baseline']:.3f}) · Log loss {o['log_loss']:.3f} · دقة {o['accuracy']:.0%} (نطاق {o['accuracy_ci'][0]:.0%}–{o['accuracy_ci'][1]:.0%})", inline=False)
        embed.add_field(name="حسب السوق", value="\n".join(f"{O.MARKETS[k].label}: n={v['n']} · Brier {v['brier']:.3f} / أساس {v['brier_baseline']:.3f}" for k, v in rep["by_market"].items())[:1024] or "—", inline=False)
        embed.add_field(name="حسب المنافسة", value="\n".join(f"{k}: n={v['n']} · Brier {v['brier']:.3f}" for k, v in list(rep["by_league"].items())[:8])[:1024] or "عينات صغيرة", inline=False)
        calibration = o.get("calibration", [])
        calibration_lines = [
            f"{item['bin']}: متوقع {item['mean_pred']:.0%} · فعلي {item['observed']:.0%} · n={item['n']}"
            for item in calibration
        ]
        embed.add_field(
            name="معايرة الاحتمالات (مجمعة للأسواق)",
            value="\n".join(calibration_lines)[:1024] or "لا توجد عينات كافية في نطاقات المعايرة.",
            inline=False,
        )
        roi = rep.get("roi")
        if roi:
            r = roi["overall"]
            lines = [f"رهانات قيمة محاكاة: {r['n']} · ربح {r['profit']:+.1f} وحدة · **ROI {r['roi']:+.1%}**",
                     f"نسبة الفوز {r['hit_rate']:.0%} (نطاق {r['hit_ci'][0]:.0%}–{r['hit_ci'][1]:.0%}) · متوسط السعر {r['avg_odds']:.2f}"]
            if r.get("roi_ci95"):
                lines.append(f"نطاق ROI 95%: {r['roi_ci95'][0]:+.1%} إلى {r['roi_ci95'][1]:+.1%}")
            if r.get("mean_clv") is not None:
                lines.append(f"متوسط CLV مقابل إغلاق Pinnacle: {r['mean_clv']:+.1%} (n={r['clv_bets']})")
            lines += [f"{O.MARKETS[k].label}: n={v['n']} · ROI {v['roi']:+.1%}" for k, v in list(roi["by_market"].items())[:6]]
            embed.add_field(name="💰 العائد بأسعار ما قبل الإغلاق", value="\n".join(lines)[:1024], inline=False)
            roi_note = f"ROI بوحدة ثابتة على اختيارات EV ≥ {roi['threshold']:.0%} بأسعار ما قبل الإغلاق"
        else:
            roi_note = "ROI غير محسوب: أسعار ما قبل الإغلاق غير مخزنة؛ أسعار الإغلاق تُستخدم لقياس CLV فقط"
        split = "حسب الموسم" if rep.get("split") == "season" else "زمني (موسم واحد فقط)"
        embed.set_footer(text=f"تدريب {rep['train_matches']} / اختبار {rep['test_matches']} مباراة · تقسيم {split} · بلا تسرب · {roi_note}")
        await i.followup.send(embed=embed)

    @bot.tree.command(name="lossreview", description="تحليل أنماط التذاكر الخاسرة المحفوظة")
    async def lossreview(i: discord.Interaction):
        if not allowed(i):
            return await deny(i)
        with session_scope() as s:
            u = S.get_user(s, i.user.id, "ar")
            rows = s.query(D.HistoricalBet).filter_by(user_id=u.id, result="lost").order_by(D.HistoricalBet.id.desc()).limit(100).all()
            if not rows:
                return await i.response.send_message("📸 لا توجد تذاكر خاسرة مؤكدة في السجل. أرسل صورة عبر /upload ثم راجع البيانات واضغط تأكيد الحفظ.", ephemeral=True)
            by_market = {}
            by_band = {}
            for b in rows:
                market = b.market or "غير محدد"
                by_market[market] = by_market.get(market, 0) + 1
                band = "غير معروف" if not b.odds else ("1.01–1.50" if b.odds < 1.5 else "1.50–2.00" if b.odds < 2 else "2.00–3.00" if b.odds < 3 else "3.00+")
                by_band[band] = by_band.get(band, 0) + 1
            lines = ["🔬 **مراجعة أنماط الخسائر**", f"عدد الاختيارات الخاسرة المحفوظة: **{len(rows)}**", "", "**حسب نوع السوق:**"]
            lines += [f"• {k}: {v}" for k, v in sorted(by_market.items(), key=lambda x: x[1], reverse=True)]
            lines += ["", "**حسب السعر:**"] + [f"• {k}: {v}" for k, v in sorted(by_band.items(), key=lambda x: x[1], reverse=True)]
            fx = [{"home": f.home_team.name, "away": f.away_team.name, "hg": f.home_goals, "ag": f.away_goals,
                   "league": f.league.name if f.league else None}
                  for f in s.query(D.Fixture).filter(D.Fixture.status == "FINISHED", D.Fixture.home_goals.is_not(None)).all()]
            allbets = [{"home_team": b.home_team, "away_team": b.away_team, "market": b.market, "selection": b.selection,
                        "odds": b.odds, "league": b.league, "is_accumulator": b.is_accumulator}
                       for b in s.query(D.HistoricalBet).filter(D.HistoricalBet.user_id == u.id, D.HistoricalBet.result.in_(("won", "lost"))).all()]
            rv = LR.review(allbets, fx)
            lines += ["", "**الربط بالنتائج الفعلية:**", f"• رُبط {rv['linked']} من {rv['total']} (غير مربوط {rv['unlinked']}، غير قابل للتقييم {rv['ungradable']})"]
            if rv["overall_hit_rate"] is not None:
                lines.append(f"• نسبة نجاح الاختيارات المربوطة: {rv['overall_hit_rate']:.0%}")
            lines += [f"⚠️ {w}" for w in rv["weak_patterns"]] or [f"• لا نمط ضعيف موثوق (يلزم {LR.MIN_PATTERN}+ اختيارات لكل نمط)."]
            lines += ["", "🧠 هذه مؤشرات وصفية من سجلك وليست إثباتاً لسبب الخسارة. لا يمكن استنتاج خطأ تكتيكي أو إصابة من صورة التذكرة وحدها."]
        await i.response.send_message("\n".join(lines)[:1900], ephemeral=True)
