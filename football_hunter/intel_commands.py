"""Intelligence, market, external-data and calculator slash commands."""
from __future__ import annotations

import asyncio
import io
import json
import os
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from football_hunter import service as S
from football_hunter import cards as CARDS
from football_hunter import learning as LEARN
from football_hunter import patterns as PAT
from football_hunter import steam as STEAM
from football_hunter import track_record as TR
from football_hunter.analytics import market as MK
from football_hunter.analytics import simulation as SIM
from football_hunter.analytics.fusion import FAMILY_LABELS
from football_hunter.analytics.odds import kelly_fraction, margin, remove_margin
from football_hunter.analytics.risk import WARNING
from football_hunter.config import get_settings
from football_hunter.data.providers import DataUnavailable
from football_hunter.data.teams import match_pair, team_similarity
from football_hunter.db import models as D
from football_hunter.db.session import session_scope

SEL_LABELS = {"home": "1", "draw": "X", "away": "2", "over": "أكثر", "under": "أقل", "yes": "نعم", "no": "لا",
              "1X": "1X", "X2": "X2", "12": "12"}
MARKET_LABELS = {"1X2": "نتيجة المباراة 1X2", "BTTS": "الفريقان يسجلان", "DNB": "إلغاء الرهان عند التعادل"}
MARKET_ORDER = ["1X2", "OU2.5", "BTTS", "OU1.5", "OU3.5", "OU0.5", "DNB"]
MOVE_EMOJI = {"steam": "🔥 دخول مال", "drift": "🧊 ابتعاد", "stable": "➖ مستقر"}
CATEGORY_EMOJI = {"injury": "🚑", "suspension": "🟥", "lineup": "📋", "coach": "🧑‍💼", "transfer": "🔁"}
MODE_CHOICES = [
    app_commands.Choice(name="⚖️ متوازن (القوة الشاملة)", value="balanced"),
    app_commands.Choice(name="💎 قيمة (سعر أعلى من العادل)", value="value"),
    app_commands.Choice(name="🎯 احتمال (أعلى احتمال تحفظي)", value="probability"),
]


def market_label(market: str) -> str:
    if market.startswith("OU"):
        return f"الأهداف {market[2:]}"
    return MARKET_LABELS.get(market, market)


def stat_line(pred: dict, title: str) -> str:
    """One compact line: expected total and the clearest over/under, vs the league average."""
    ou = pred["over_under"]
    pick = min(ou.items(), key=lambda kv: abs(kv[1] - 0.5))  # the most informative (least 50/50) line
    far = max(ou.items(), key=lambda kv: abs(kv[1] - 0.5))
    return (f"**{title}:** متوقع ~{pred['expected_total']:.1f} (معدل الدوري {pred['league_average']:.1f}) · "
            f"أكثر من {far[0]:g}: {far[1]:.0%} · أكثر من {pick[0]:g}: {pick[1]:.0%}")


def kickoff_text(fx) -> str:
    ko = fx.kickoff if fx.kickoff.tzinfo else fx.kickoff.replace(tzinfo=timezone.utc)
    return ko.astimezone(S.AMSTERDAM).strftime("%d/%m %H:%M")


def is_admin(interaction) -> bool:
    raw = os.getenv("DISCORD_ALLOWED_USER_IDS", "")
    ids = {int(x.strip()) for x in raw.split(",") if x.strip().isdigit()}
    return interaction.user.id in ids


def render_pick(rank: int, row: dict) -> str:
    e, fx = row["evaluation"], row["fixture"]
    league = fx.league.name if fx.league else "منافسة غير محددة"
    lines = [f"**{rank}. {e.tier or '▫️'} {fx.home_team.name} × {fx.away_team.name}** · #{fx.id}",
             f"🏆 {league} · 🕒 {kickoff_text(fx)}",
             f"🎯 **{e.label}**" + (f" @ **{e.price:.2f}** ({e.bookmaker})" if e.price else " · لا يوجد سعر حي")]
    stats = f"📊 الاحتمال المدمج {e.probability:.0%} · التحفظي {e.conservative:.0%} · العادل {e.fair_odds:.2f}"
    if e.conservative_ev is not None:
        stats += f" · EV تحفظي **{e.conservative_ev:+.1%}**"
    lines.append(stats)
    lines.append(f"💪 قوة الإشارة **{e.score}/100** · فارق المصادر {e.spread:.0%}")
    lines.append("🧩 " + " · ".join(f"{FAMILY_LABELS.get(s.family, s.family)} {s.probability:.0%}" for s in e.signals))
    lines.extend("✅ " + reason for reason in e.reasons[:2])
    if e.warnings:
        lines.append("⚠️ " + e.warnings[0])
    return "\n".join(lines)


def no_picks_message(rows: list[dict], mode: str) -> str:
    scanned = len(rows)
    priced = sum(1 for r in rows if r["market"]["markets"])
    multi = sum(1 for r in rows if any(len(e.families) >= 2 for e in r["evaluations"]))
    insufficient = sum(1 for r in rows if "markets" not in r["analysis"])
    lines = ["🧠 **لم يجتز أي اختيار فلاتر القوة الصارمة الآن.** لن أملأ القائمة بنتائج ضعيفة.",
             f"• مباريات فُحصت: {scanned} · بأسعار سوق حديثة: {priced} · بمصدرين مستقلين على الأقل: {multi}",
             f"• مباريات بلا تاريخ كافٍ لنموذج الشكل: {insufficient}"]
    if mode == "value":
        lines.append("• وضع القيمة يتطلب سعراً حقيقياً حديثاً وEV تحفظياً موجباً بعد خصم عدم اليقين.")
    if not priced:
        lines.append("• لا توجد أسعار حديثة: فعّل PINNFEED_KEY أو ODDS_API_KEY أو مصدر football-data.co.uk المجاني ثم /syncall.")
    lines.append("جرّب وضعاً آخر أو مدة أطول، وراجع /sources و/debugdata.")
    return "\n".join(lines)


def _clip(text: str, limit: int = 1024) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def register_intel_commands(bot):
    from football_hunter.discord_bot import (allowed, deny, fixture_line, refresh_betting_inputs,
                                           send_fixture_pages, send_text)

    def settings_():
        return bot.settings if hasattr(bot, 'settings') else get_settings()

    # ------------------------------------------------------------------
    # Strongest picks (fusion engine)
    # ------------------------------------------------------------------
    @bot.tree.command(name="strongest", description="أقوى الاختيارات بعد دمج النموذج والشكل والسوق وElo وفلترة صارمة")
    @app_commands.choices(mode=MODE_CHOICES)
    @app_commands.describe(mode="طريقة الترتيب", days="المدة بالأيام (1-3)", league="جزء من اسم الدوري (اختياري)",
                           limit="عدد النتائج (1-10)")
    async def strongest(i: discord.Interaction, mode: app_commands.Choice[str] | None = None,
                        days: app_commands.Range[int, 1, 3] = 2, league: str | None = None,
                        limit: app_commands.Range[int, 1, 10] = 10):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        selected = mode.value if mode else "balanced"
        refresh_errors = await refresh_betting_inputs(bot, days=days)
        cfg = settings_()

        def scan():
            # Model fitting and the database scan run in a worker thread so the bot keeps
            # answering Discord (heartbeats, other users) while this command computes.
            with session_scope() as s:
                rows = S.intelligence_scan(s, days=days, league=league, max_age_hours=cfg.max_data_age_hours,
                                           mode=selected)
                picks = S.strongest_picks(rows, selected, limit, min_reliability_score=cfg.strongest_min_score,
                                          min_conservative_ev=cfg.strongest_min_conservative_ev,
                                          min_conservative_probability=cfg.strongest_min_probability)
                blocks = [render_pick(n, row) for n, row in enumerate(picks, 1)]
                empty = no_picks_message(rows, selected) if not picks else ""
                # Every published pick is frozen with its price for the audited track record.
                TR.record_picks(s, picks, "strongest", selected)
                record_line = TR.summary_line(TR.summary(s, 30))
                return rows, blocks, empty, record_line

        try:
            rows, blocks, empty, record_line = await asyncio.to_thread(scan)
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت قراءة قاعدة البيانات أثناء فحص أقوى النتائج. راجع /debugdata.")
        if not blocks:
            status = ("\n\n🛰️ " + "؛ ".join(refresh_errors[:3])) if refresh_errors else ""
            return await send_text(i, (empty + status + "\n" + WARNING["ar"]))
        title = {"balanced": "🧠 أقوى النتائج — متوازن", "value": "💎 أقوى النتائج — قيمة",
                 "probability": "🎯 أقوى النتائج — احتمال"}[selected]
        note = (f"{len(rows)} مباراة فُحصت · {len(blocks)} اجتازت الفلاتر · دمج مصادر مستقلة، ليس ضماناً\n"
                f"{record_line}")
        await send_fixture_pages(i, blocks, note, title=title, per_page=3)

    # ------------------------------------------------------------------
    # Market depth for one fixture
    # ------------------------------------------------------------------
    @bot.tree.command(name="market", description="عمق السوق لمباراة: إجماع الشركات وخط Pinnacle وأفضل سعر والحركة")
    @app_commands.describe(fixture_id="رقم المباراة من /today أو /tomorrow")
    async def market_cmd(i: discord.Interaction, fixture_id: app_commands.Range[int, 1, 2147483647]):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        try:
            with session_scope() as s:
                fx = s.get(D.Fixture, fixture_id)
                if fx is None:
                    return await i.followup.send("لم أجد المباراة. استخدم /today أو /searchmatch.")
                ids = S.sibling_ids(s, fx)
                analysis = MK.analyze_market(S.odds_quotes(s, ids), max_age_hours=settings_().max_data_age_hours)
                embed = market_embed(fx, analysis)
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت قراءة الأسعار. راجع /debugdata.")
        await i.followup.send(embed=embed)

    # ------------------------------------------------------------------
    # Market-wide scanners
    # ------------------------------------------------------------------
    def upcoming_markets(s, days: int):
        now = datetime.now(timezone.utc)
        for group in S.group_fixtures(S.fixtures_between(s, now, now + timedelta(days=days))):
            fx = group[0]
            if fx.status not in ("SCHEDULED", "TIMED"):
                continue
            quotes = S.odds_quotes(s, [x.id for x in group])
            if quotes:
                yield fx, MK.analyze_market(quotes, max_age_hours=settings_().max_data_age_hours)

    @bot.tree.command(name="sharpvalue", description="أسعار شركات أعلى من خط Pinnacle العادل (قيمة مقابل السوق الحاد)")
    @app_commands.describe(min_edge="أقل أفضلية بالنسبة المئوية (افتراضي 2)", days="المدة بالأيام (1-3)")
    async def sharpvalue(i: discord.Interaction, min_edge: app_commands.Range[float, 0.5, 20.0] = 2.0,
                         days: app_commands.Range[int, 1, 3] = 3):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        refresh_errors = await refresh_betting_inputs(bot, days=days)
        found, scanned, with_sharp = [], 0, 0
        with session_scope() as s:
            for fx, analysis in upcoming_markets(s, days):
                scanned += 1
                with_sharp += any(m["has_sharp"] for m in analysis["markets"].values())
                for bet in MK.sharp_value_bets(analysis, min_edge / 100):
                    found.append((bet, f"{fx.home_team.name} × {fx.away_team.name}", fx.id, kickoff_text(fx)))
        found.sort(key=lambda row: row[0]["edge"], reverse=True)
        lines = []
        for n, (bet, match, fid, ko) in enumerate(found[:15], 1):
            lines.append(f"**{n}. {match}** · #{fid} · {ko}\n"
                         f"   {market_label(bet['market'])} {SEL_LABELS.get(bet['selection'], bet['selection'])}"
                         f" @ **{bet['odds']:.2f}** ({bet['bookmaker']}) · العادل الحاد {bet['fair_odds']:.2f}"
                         f" · أفضلية **{bet['edge']:+.1%}** · عمر السعر {bet['age_hours']:.1f}س")
        if not lines:
            text = (f"لا توجد أسعار تتفوق على الخط الحاد بـ {min_edge:.1f}% أو أكثر. مباريات بأسعار: {scanned}"
                    f" · بوجود شركة حادة (Pinnacle/بورصة): {with_sharp}.\n"
                    "هذه الأداة تحتاج أسعاراً من عدة شركات ومنها شركة حادة (PinnFeed أو The Odds API أو football-data.co.uk).")
        else:
            text = ("💎 **قيمة مقابل الخط الحاد**\nالمقارنة مع احتمال Pinnacle/البورصة بعد إزالة الهامش (طريقة Shin).\n\n"
                    + "\n".join(lines))
        if refresh_errors:
            text += "\n\n🛰️ " + "؛ ".join(refresh_errors[:3])
        await send_text(i, (text + "\n" + WARNING["ar"]))

    @bot.tree.command(name="arbitrage", description="فرص المراجحة النظرية بين الشركات مع توزيع المبالغ")
    @app_commands.describe(stake="المبلغ الإجمالي لحساب التوزيع (افتراضي 100)")
    async def arbitrage(i: discord.Interaction, stake: app_commands.Range[float, 1.0, 1_000_000.0] = 100.0):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        await refresh_betting_inputs(bot, days=3)
        found = []
        with session_scope() as s:
            for fx, analysis in upcoming_markets(s, 3):
                for market, data in analysis["markets"].items():
                    if data["arbitrage"]:
                        found.append((data["arbitrage"], market, fx))
        found.sort(key=lambda row: row[0]["profit"], reverse=True)
        if not found:
            return await i.followup.send("🔍 لا توجد فرص مراجحة حالياً بين الأسعار المخزنة الحديثة. "
                                         "هذا طبيعي: الفرص نادرة وتختفي بسرعة وتحتاج أسعاراً من شركات متعددة.")
        lines = ["♻️ **فرص مراجحة نظرية** (تحقق من الأسعار قبل أي قرار — قد تتغير أو تُلغى أو تُحدّ الحسابات)"]
        for arb, market, fx in found[:8]:
            lines.append(f"\n**{fx.home_team.name} × {fx.away_team.name}** · #{fx.id} · {market_label(market)}"
                         f" · ربح نظري **{arb['profit']:+.2%}**")
            for sel, share in arb["stakes"].items():
                lines.append(f"   {SEL_LABELS.get(sel, sel)}: {share * stake:.2f} لدى {arb['books'][sel]}")
        await send_text(i, ("\n".join(lines) + "\n" + WARNING["ar"]))

    @bot.tree.command(name="movers", description="أكبر تحركات الأسعار: دخول المال الذكي أو ابتعاد السوق")
    async def movers(i: discord.Interaction):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        await refresh_betting_inputs(bot, days=3)
        moves = []
        with session_scope() as s:
            for fx, analysis in upcoming_markets(s, 3):
                for market, data in analysis["markets"].items():
                    for sel, row in data["selections"].items():
                        mv = row["movement"]
                        if mv and abs(mv["probability_delta"]) >= 0.015:
                            moves.append((abs(mv["probability_delta"]), mv, market, sel, fx))
        moves.sort(key=lambda row: row[0], reverse=True)
        if not moves:
            return await i.followup.send("➖ لا توجد تحركات أسعار ملحوظة بعد. الحركة تُحسب من أول سعر مخزن لكل شركة؛ "
                                         "تزداد دقتها مع تكرار المزامنة.")
        lines = ["📉📈 **أكبر تحركات السوق** (تغير الاحتمال العادل من الافتتاح حتى الآن)"]
        for _, mv, market, sel, fx in moves[:12]:
            lines.append(f"• {MOVE_EMOJI[mv['direction']]} **{fx.home_team.name} × {fx.away_team.name}** · #{fx.id} · "
                         f"{market_label(market)} {SEL_LABELS.get(sel, sel)}: {mv['probability_delta']:+.1%}"
                         f" (السعر {mv['price_change']:+.1%}، تحركت {mv['moved_books']} من {mv['books']} شركة)")
        await send_text(i, "\n".join(lines))

    # ------------------------------------------------------------------
    # Full match dossier
    # ------------------------------------------------------------------
    @bot.tree.command(name="matchreport", description="ملف شامل للمباراة من كل المصادر مع الحكم النهائي")
    @app_commands.describe(fixture_id="رقم المباراة", with_news="إضافة عناوين الأخبار (أبطأ قليلاً)")
    async def matchreport(i: discord.Interaction, fixture_id: app_commands.Range[int, 1, 2147483647],
                          with_news: bool = True):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        cfg = settings_()
        try:
            with session_scope() as s:
                fx = s.get(D.Fixture, fixture_id)
                if fx is None:
                    return await i.followup.send("لم أجد المباراة. استخدم /today أو /searchmatch.")
                home, away = fx.home_team.name, fx.away_team.name
                ko = fx.kickoff if fx.kickoff.tzinfo else fx.kickoff.replace(tzinfo=timezone.utc)
                rows = S.intelligence_scan(s, days=1, now=ko - timedelta(minutes=1), max_age_hours=cfg.max_data_age_hours,
                                           fixture_ids={fx.id}) if fx.status in ("SCHEDULED", "TIMED") else []
                embed = discord.Embed(title=f"🗂️ ملف المباراة — {home} × {away}",
                                      description=fixture_line(fx), color=discord.Color.dark_teal())
                if not rows:
                    embed.add_field(name="الحالة", value="المباراة ليست مجدولة قادمة أو لا تتوفر بيانات كافية للتحليل.",
                                    inline=False)
                else:
                    row = rows[0]
                    analysis, market, pred = row["analysis"], row["market"], row["prediction"]
                    if pred:
                        p = pred["markets"]["1X2"]
                        report = SIM.simulate_scorelines(pred["matrix"], simulations=20000, seed=7, top_n=3)
                        embed.add_field(name="🧮 نموذج الأهداف + المحاكاة", value=_clip(
                            f"xG {pred['xg_home']:.2f} – {pred['xg_away']:.2f} · 1 {p['home']:.0%} · X {p['draw']:.0%} · 2 {p['away']:.0%}\n"
                            f"أكثر من 2.5: {pred['markets']['OU2.5']['over']:.0%} · الفريقان يسجلان: {pred['markets']['BTTS']['yes']:.0%}\n"
                            "النتائج الأرجح: " + "، ".join(f"{r['score']} ({r['exact_probability']:.0%})" for r in report["top_scores"])
                            + ("\n📏 الاحتمالات مصحَّحة تلقائياً من نتائج سابقة (/accuracy)" if pred.get("calibrated") else "")),
                            inline=False)
                    if "markets" in analysis:
                        form = analysis["form"]
                        lines = [f"الموثوقية {analysis['reliability']}/100 · مواجهات مباشرة {analysis['h2h']['n']}"]
                        for team in (home, away):
                            f = form.get(team) if form else None
                            if f:
                                lines.append(f"{team}: {f['ppg']:.2f} نقطة · يسجل {f['gf']:.2f} · يستقبل {f['ga']:.2f} ({f['n']} م)")
                        lines += ["🚩 " + r for r in analysis["risks"][:2]]
                        embed.add_field(name="📋 الشكل والإحصاءات", value=_clip("\n".join(lines)), inline=False)
                    else:
                        embed.add_field(name="📋 الشكل والإحصاءات", value=analysis.get("insufficient", "غير متاح"),
                                        inline=False)
                    if market["markets"]:
                        one = market["markets"].get("1X2")
                        lines = [f"الشركات: {len(market['books'])} · جودة السوق {market['quality']}/100"]
                        if one:
                            sels = one["selections"]
                            ref = "الخط الحاد" if one["has_sharp"] else "الإجماع"
                            lines.append(f"{ref}: " + " · ".join(
                                f"{SEL_LABELS[k]} {(v['sharp'] or v['consensus']):.0%} (أفضل {v['best_odds']:.2f})"
                                for k, v in sels.items() if v["best_odds"]))
                            moves = [f"{SEL_LABELS[k]} {MOVE_EMOJI[v['movement']['direction']]}" for k, v in sels.items()
                                     if v["movement"] and v["movement"]["direction"] != "stable"]
                            if moves:
                                lines.append("الحركة: " + " · ".join(moves))
                        embed.add_field(name="💹 السوق", value=_clip("\n".join(lines)), inline=False)
                    else:
                        embed.add_field(name="💹 السوق", value="لا توجد أسعار حديثة لهذه المباراة.", inline=False)
                    elo = S.external_probabilities(s, list(row["group"])) or S.internal_elo_probabilities(s, fx)
                    if elo.get(("1X2", "home")):
                        embed.add_field(name="📐 تصنيف Elo", value=(
                            f"1 {elo[('1X2', 'home')]:.0%} · X {elo[('1X2', 'draw')]:.0%} · 2 {elo[('1X2', 'away')]:.0%}"),
                            inline=False)
                    stat_lines = []
                    for stat, title in (("corners", "ركنيات"), ("cards", "كروت")):
                        pred = S.predict_match_stats(s, fx, stat)
                        if pred:
                            stat_lines.append(stat_line(pred, title))
                    if stat_lines:
                        embed.add_field(name="📐 ركنيات وكروت (وصفي)", value=_clip("\n".join(stat_lines)
                                        + "\nتقديرات من المعدلات للسياق فقط، ليست أفضلية على السوق."), inline=False)
                    best = sorted(row["evaluations"], key=lambda e: (e.tier is not None, e.score), reverse=True)[:3]
                    if best:
                        verdict = []
                        for e in best:
                            price = f" @ {e.price:.2f}" if e.price else ""
                            ev = f" · EV {e.conservative_ev:+.1%}" if e.conservative_ev is not None else ""
                            verdict.append(f"{e.tier or '▫️'} **{e.label}**{price} · {e.probability:.0%} (تحفظي {e.conservative:.0%})"
                                           f" · قوة {e.score}{ev} · مصادر: {len(e.families)}")
                        embed.add_field(name="🏁 الحكم النهائي (محرك الدمج)", value=_clip("\n".join(verdict)), inline=False)
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت قراءة بيانات المباراة. راجع /debugdata.")
        news = getattr(bot, "news", None)
        if with_news and news is not None and news.configured:
            items = []
            for team in (home, away):
                try:
                    items += [(team, n) for n in (await news.team_news(team))[:2]]
                except DataUnavailable:
                    continue
            if items:
                embed.add_field(name="📰 أخبار للتحقق (غير مؤكدة)", value=_clip("\n".join(
                    f"{''.join(CATEGORY_EMOJI.get(c, '') for c in n.categories) or '📰'} [{n.title[:90]}]({n.link})"
                    f" — {n.source}" for _team, n in items)), inline=False)
        embed.set_footer(text="دمج مصادر مستقلة بأوزان حسب الموثوقية. احتمالات وليست ضمانات؛ القرار والرهان يدويان.")
        await i.followup.send(embed=embed)

    # ------------------------------------------------------------------
    # External intelligence: news, injuries, line-ups, Elo, web extraction
    # ------------------------------------------------------------------
    async def team_news(team: str, language: str = "en"):
        news = getattr(bot, "news", None)
        if news is None or not news.configured:
            raise DataUnavailable("مصدر الأخبار غير مفعل (NEWS_ENABLED)", "not_configured")
        return await news.team_news(team, language)

    def news_lines(items, limit=8):
        out = []
        for n in items[:limit]:
            emoji = "".join(CATEGORY_EMOJI.get(c, "") for c in n.categories) or "📰"
            when = n.published.astimezone(S.AMSTERDAM).strftime("%d/%m %H:%M") if n.published else "?"
            flag = " · ❔ صياغة غير مؤكدة" if n.speculative else ""
            out.append(f"{emoji} [{n.title[:110]}]({n.link})\n   {n.source} · ثقة المصدر {n.trust:.0%} · {when}{flag}")
        return out

    @bot.tree.command(name="news", description="آخر أخبار الفريق مصنفة حسب النوع وموثوقية المصدر")
    @app_commands.choices(language=[app_commands.Choice(name="English", value="en"),
                                    app_commands.Choice(name="العربية", value="ar")])
    async def news_cmd(i: discord.Interaction, team: app_commands.Range[str, 2, 60],
                       language: app_commands.Choice[str] | None = None):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        try:
            items = await team_news(team, language.value if language else "en")
        except DataUnavailable as exc:
            return await i.followup.send(f"⚠️ {exc}")
        if not items:
            return await i.followup.send(f"📰 لا توجد أخبار حديثة ذات صلة بـ **{team}** خلال 7 أيام.")
        embed = discord.Embed(title=f"📰 أخبار {team}", description=_clip("\n".join(news_lines(items)), 4000),
                              color=discord.Color.dark_blue())
        embed.set_footer(text="عناوين من مصادر عامة للتحقق فقط؛ لا تُعتبر تأكيداً لإصابة أو تشكيلة.")
        await i.followup.send(embed=embed)

    async def fixture_news(i, fixture_id: int, categories: set[str], title: str, empty: str):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        with session_scope() as s:
            fx = s.get(D.Fixture, fixture_id)
            if fx is None:
                return await i.followup.send("لم أجد المباراة. استخدم /today.")
            teams = (fx.home_team.name, fx.away_team.name)
        embed = discord.Embed(title=f"{title} — {teams[0]} × {teams[1]}", color=discord.Color.orange())
        any_found = False
        for team in teams:
            try:
                items = [n for n in await team_news(team) if categories & set(n.categories)]
            except DataUnavailable as exc:
                return await i.followup.send(f"⚠️ {exc}. لا أستنتج عدم وجود إصابات من غياب البيانات.")
            any_found |= bool(items)
            embed.add_field(name=team, value=_clip("\n".join(news_lines(items, 4)) or empty), inline=False)
        embed.set_footer(text=("عناوين أخبار عامة غير مؤكدة؛ تحقق من المصدر الرسمي للنادي. "
                               + ("" if any_found else "غياب العناوين لا يعني غياب الإصابات.")))
        await i.followup.send(embed=embed)

    @bot.tree.command(name="injuries", description="عناوين الإصابات والإيقافات لفريقي المباراة (من مصادر عامة)")
    async def injuries(i: discord.Interaction, fixture_id: app_commands.Range[int, 1, 2147483647]):
        await fixture_news(i, fixture_id, {"injury", "suspension"}, "🚑 الإصابات والإيقافات",
                           "لا عناوين حديثة عن إصابات أو إيقافات.")

    @bot.tree.command(name="lineups", description="أخبار التشكيلات المتوقعة لفريقي المباراة (من مصادر عامة)")
    async def lineups(i: discord.Interaction, fixture_id: app_commands.Range[int, 1, 2147483647]):
        await fixture_news(i, fixture_id, {"lineup", "injury"}, "📋 أخبار التشكيلة",
                           "لا عناوين حديثة عن التشكيلة. التشكيلات الرسمية تُعلن عادة قبل ساعة من المباراة.")

    @bot.tree.command(name="elo", description="تصنيف Elo الداخلي للفريق ومركزه واحتمالات مبارياته القادمة")
    async def elo_cmd(i: discord.Interaction, team: app_commands.Range[str, 2, 60]):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        try:
            with session_scope() as s:
                engine = S.elo_engine(s)
                table = engine.table()
                if not table:
                    return await i.followup.send("📐 لا توجد نتائج كافية بعد لحساب التصنيف. شغّل /syncall لاستيراد التاريخ.")
                score, idx = max((team_similarity(team, row[0]), n) for n, row in enumerate(table))
                if score < 0.78:
                    return await i.followup.send(f"لم أجد **{team}** بين {len(table)} فريقاً لديهم 8 مباريات على الأقل. "
                                                 "جرّب الاسم الإنجليزي كما يظهر في /today.")
                name, rating, games = table[idx]
                lines = [f"📐 **{name}** — تصنيف Elo **{rating:.0f}** · المركز #{idx + 1} من {len(table)} فريقاً"
                         f" · محسوب من {games} مباراة"]
                neighbours = [row for row in table[max(0, idx - 2): idx + 3] if row[0] != name]
                lines.append("الأقرب تصنيفاً: " + "، ".join(f"{n} {r:.0f}" for n, r, _ in neighbours))
                now = datetime.now(timezone.utc)
                for fx in S.fixtures_between(s, now, now + timedelta(days=10)):
                    if max(team_similarity(name, fx.home_team.name), team_similarity(name, fx.away_team.name)) < 0.78:
                        continue
                    probs = S.internal_elo_probabilities(s, fx)
                    if probs:
                        lines.append(f"🗓️ {fx.home_team.name} × {fx.away_team.name} · #{fx.id} · {kickoff_text(fx)}: "
                                     f"1 {probs[('1X2', 'home')]:.0%} · X {probs[('1X2', 'draw')]:.0%}"
                                     f" · 2 {probs[('1X2', 'away')]:.0%}")
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت قراءة النتائج لحساب التصنيف. راجع /debugdata.")
        lines.append("\nتصنيف محسوب داخلياً من النتائج المخزنة (لا يعتمد على أي موقع خارجي)، وجرى ضبطه واختباره على "
                     "آلاف المباريات الحقيقية. السوق يبقى المرجع الأدق؛ Elo إشارة مساعدة.")
        await send_text(i, "\n".join(lines))

    @bot.tree.command(name="webextract", description="المستخرج الذكي: فك ترميز البيانات المضمنة في صفحة عامة (للمشرفين)")
    @app_commands.describe(url="رابط صفحة عامة http/https")
    async def webextract(i: discord.Interaction, url: app_commands.Range[str, 10, 2000]):
        if not is_admin(i):
            return await i.response.send_message("🔒 المستخرج الذكي متاح فقط للأرقام المحددة في DISCORD_ALLOWED_USER_IDS.",
                                                 ephemeral=True)
        cfg = settings_()
        if not cfg.web_extract_enabled:
            return await i.response.send_message("⚠️ المستخرج الذكي معطل (WEB_EXTRACT_ENABLED=false).", ephemeral=True)
        await i.response.defer(ephemeral=True, thinking=True)
        extractor = getattr(bot, "extractor", None)
        if extractor is None:
            from football_hunter.web.extractor import SmartExtractor
            from football_hunter.web.fetcher import SafeFetcher
            domains = {d.strip().lower() for d in cfg.web_extract_allowed_domains.split(",") if d.strip()}
            extractor = bot.extractor = SmartExtractor(SafeFetcher(max_bytes=cfg.web_extract_max_bytes,
                                                                   allowed_domains=domains or None))
        report = await extractor.extract(url)
        embed = webextract_embed(report)
        if report.ok:
            with session_scope() as s:
                now = datetime.now(timezone.utc)
                candidates = [(fx.home_team.name, fx.away_team.name, fx.kickoff, fx)
                              for fx in S.fixtures_between(s, now - timedelta(days=3), now + timedelta(days=10))]
                checks = []
                for event in report.events[:8]:
                    start = _parse_start(event.get("start"))
                    hit = match_pair(event["home"], event["away"], start, candidates, tolerance_hours=36 if start else 240)
                    if hit is None:
                        checks.append(f"• {event['home']} × {event['away']} — غير موجودة في قاعدة البيانات")
                        continue
                    ko = hit.kickoff if hit.kickoff.tzinfo else hit.kickoff.replace(tzinfo=timezone.utc)
                    same = start is not None and abs((ko - start).total_seconds()) <= 3600
                    checks.append(f"• {event['home']} × {event['away']} — ✅ مطابقة #{hit.id}"
                                  + (" · الوقت متطابق" if same else " · ⚠️ تحقق من الوقت" if start else ""))
                if checks:
                    embed.add_field(name="🔁 التحقق المتقاطع مع قاعدة البيانات", value=_clip("\n".join(checks)), inline=False)
            payload = {"url": report.url, "final_url": report.final_url, "fetched_at": report.fetched_at.isoformat(),
                       "content_hash": report.content_hash, "reliability": report.reliability, "layers": report.layers,
                       "meta": report.meta, "events": report.events, "odds": report.odds,
                       "json_ld": report.json_ld[:20], "embedded": report.embedded[:10], "tables": report.tables[:10]}
            raw = json.dumps(payload, ensure_ascii=False, default=str, indent=1).encode("utf-8")[:7_500_000]
            await i.followup.send(embed=embed, file=discord.File(io.BytesIO(raw), filename="extraction.json"),
                                  ephemeral=True)
        else:
            await i.followup.send(embed=embed, ephemeral=True)

    # ------------------------------------------------------------------
    # Audited track record
    # ------------------------------------------------------------------
    @bot.tree.command(name="record", description="سجل أداء البوت: كل اختيار بسعره ونتيجته والربح والتفوق على سعر الإغلاق")
    @app_commands.describe(days="الفترة بالأيام (افتراضي 30، 0 = كل السجل)")
    async def record(i: discord.Interaction, days: app_commands.Range[int, 0, 3650] = 30):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        try:
            with session_scope() as s:
                TR.settle_picks(s)
                stats = TR.summary(s, days or None)
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت قراءة سجل الأداء. راجع /debugdata.")
        await i.followup.send(embed=record_embed(stats))

    @bot.tree.command(name="accuracy", description="دقة نموذج الأهداف على نتائج حقيقية: قبل التصحيح وبعده ومقارنة بالسوق")
    async def accuracy(i: discord.Interaction):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        try:
            with session_scope() as s:
                info = S.model_calibration(s)
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت قراءة النتائج المخزنة. راجع /debugdata.")
        await i.followup.send(embed=accuracy_embed(info))

    @bot.tree.command(name="corners", description="إحصاء الركنيات والكروت لمباراة: شكل الفريقين والمدى المتوقع (وصفي)")
    @app_commands.describe(fixture_id="رقم المباراة من /today أو /matchreport")
    async def corners(i: discord.Interaction, fixture_id: app_commands.Range[int, 1, 2147483647]):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        try:
            with session_scope() as s:
                fx = s.get(D.Fixture, fixture_id)
                if fx is None:
                    return await i.followup.send("لم أجد مباراة بهذا الرقم. استعمل /today أو /searchmatch.")
                preds = {stat: S.predict_match_stats(s, fx, stat) for stat in ("corners", "cards")}
                embed = corners_embed(fx, preds)
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت قراءة الإحصاءات. راجع /debugdata.")
        await i.followup.send(embed=embed)

    @bot.tree.command(name="correct_score", description="أرجح النتائج الدقيقة للمباراة مع احتمال كل نتيجة ومحاكاة")
    @app_commands.describe(fixture_id="رقم المباراة", simulations="عدد المحاكاات (افتراضي 200 ألف)")
    async def correct_score(i: discord.Interaction, fixture_id: app_commands.Range[int, 1, 2147483647],
                            simulations: app_commands.Range[int, 1000, 1000000] = 200_000):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        try:
            with session_scope() as s:
                fx = s.get(D.Fixture, fixture_id)
                if fx is None:
                    return await i.followup.send("لم أجد مباراة بهذا الرقم. استعمل /today أو /searchmatch.")
                pred = S.predict_fixture(s, fx)
                if not pred:
                    return await i.followup.send(
                        "لا توجد نتائج سابقة كافية لبناء نموذج أهداف لهذه المباراة. شغّل /syncall أو جرّب لاحقاً.")
                report = SIM.simulate_scorelines(pred["matrix"], simulations=int(simulations), seed=7, top_n=7)
                from football_hunter.data.statsbomb_import import fixture_player_sot_leaders
                report["player_shot_leaders"] = fixture_player_sot_leaders(s, fx)
                embed = correct_score_embed(fx, pred, report)
        except (SQLAlchemyError, ValueError):
            return await i.followup.send("⚠️ تعذر حساب النتائج الدقيقة. راجع /debugdata.")
        await i.followup.send(embed=embed)

    @bot.tree.command(name="team_intelligence", description="ملف الفريق الكامل: Elo، شكل، أنماط، ركنيات، شوطان، قادم")
    @app_commands.describe(team="اسم الفريق كما يظهر في /today")
    async def team_intelligence(i: discord.Interaction, team: app_commands.Range[str, 2, 60]):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        try:
            with session_scope() as s:
                profile = S.team_profile(s, team)
                if profile is None:
                    return await i.followup.send(
                        f"لم أجد فريقاً باسم **{team}** بين الفرق المخزنة. جرّب الاسم الإنجليزي كما يظهر في /today، "
                        "أو شغّل /syncall لاستيراد مزيد من النتائج.")
                patterns = [p for p in PAT.scan(s, league=profile["league"]) if p.team == profile["name"]][:5]
                embed = team_profile_embed(profile, patterns)
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت قراءة بيانات الفريق. راجع /debugdata.")
        await i.followup.send(embed=embed)

    @bot.tree.command(name="learning_memory", description="ذاكرة التعلم: رهاناتك المحفوظة مقابل النتائج ورأي النموذج وقتها")
    @app_commands.describe(days="الفترة بالأيام (0 = كل السجل)")
    async def learning_memory(i: discord.Interaction, days: app_commands.Range[int, 0, 3650] = 0):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(ephemeral=True, thinking=True)
        try:
            with session_scope() as s:
                user = S.get_user(s, i.user.id, "ar")
                data = LEARN.memory(s, user.id, days or None)
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت قراءة السجل. راجع /debugdata.")
        await i.followup.send(embed=learning_embed(data, days))

    @bot.tree.command(name="deep_match", description="فك شفرة المباراة: كل المحركات في تقرير واحد مترابط")
    @app_commands.describe(fixture_id="رقم المباراة", with_news="إضافة عناوين الإصابات والتشكيلات (أبطأ)")
    async def deep_match(i: discord.Interaction, fixture_id: app_commands.Range[int, 1, 2147483647],
                         with_news: bool = True):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        cfg = settings_()
        try:
            with session_scope() as s:
                fx = s.get(D.Fixture, fixture_id)
                if fx is None:
                    return await i.followup.send("لم أجد مباراة بهذا الرقم. استعمل /today أو /searchmatch.")
                teams = (fx.home_team.name, fx.away_team.name)
                ko = S._utc(fx.kickoff)
                upcoming = fx.status in ("SCHEDULED", "TIMED")
                rows = S.intelligence_scan(s, days=1, now=ko - timedelta(minutes=1),
                                           max_age_hours=cfg.max_data_age_hours,
                                           fixture_ids={fx.id}) if upcoming else []
                row = rows[0] if rows else None
                ids = S.sibling_ids(s, fx)
                bundle = {
                    "row": row,
                    "elo": S.external_probabilities(s, ids) or S.internal_elo_probabilities(s, fx),
                    "halves": S.predict_halves(s, fx),
                    "corners": S.predict_match_stats(s, fx, "corners"),
                    "cards": S.predict_match_stats(s, fx, "cards"),
                    "alerts": list(s.scalars(select(D.PriceAlert).where(
                        D.PriceAlert.fixture_id.in_(ids)).order_by(D.PriceAlert.created_at.desc()).limit(3))),
                    "patterns": [p for p in PAT.scan(s, league=fx.league.name if fx.league else None)
                                 if p.team in teams][:6],
                    "upcoming": upcoming,
                }
                embeds = deep_match_embeds(fx, bundle)
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت قراءة بيانات المباراة. راجع /debugdata.")
        news = await _steam_news(bot, teams) if with_news else []
        if news:
            embeds[-1].add_field(name="📰 عناوين حديثة (غير مؤكدة)", value=_clip(
                "\n".join(f"• {n.title[:130]} — {n.source}" for n in news[:3])), inline=False)
        await i.followup.send(embeds=embeds)

    @bot.tree.command(name="halves", description="تحليل الشوطين: أهداف كل شوط ونتيجته واحتمالات أكثر/أقل داخله")
    @app_commands.describe(fixture_id="رقم المباراة")
    async def halves(i: discord.Interaction, fixture_id: app_commands.Range[int, 1, 2147483647]):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        try:
            with session_scope() as s:
                fx = s.get(D.Fixture, fixture_id)
                if fx is None:
                    return await i.followup.send("لم أجد مباراة بهذا الرقم. استعمل /today أو /searchmatch.")
                embed = halves_embed(fx, S.predict_halves(s, fx))
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت قراءة بيانات الشوطين. راجع /debugdata.")
        await i.followup.send(embed=embed)

    @bot.tree.command(name="unibet", description="أسعار Unibet لمباراة ومقارنتها بالسوق والخط الحاد")
    @app_commands.describe(fixture_id="رقم المباراة")
    async def unibet(i: discord.Interaction, fixture_id: app_commands.Range[int, 1, 2147483647]):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        try:
            with session_scope() as s:
                fx = s.get(D.Fixture, fixture_id)
                if fx is None:
                    return await i.followup.send("لم أجد مباراة بهذا الرقم. استعمل /today أو /searchmatch.")
                ids = S.sibling_ids(s, fx)
                quotes = S.odds_quotes(s, ids)
                analysis = MK.analyze_market(quotes, max_age_hours=settings_().max_data_age_hours)
                embed = bookmaker_embed(fx, quotes, analysis, "Unibet")
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت قراءة الأسعار. راجع /debugdata.")
        await i.followup.send(embed=embed)

    @bot.tree.command(name="slim_kaart_builder", description="بناء بطاقة ذكية تصل لسعر إجمالي مطلوب بأعلى احتمال ممكن")
    @app_commands.describe(target_odds="السعر الإجمالي المطلوب (مثلاً 20)", profile="أسلوب البناء",
                           min_legs="أقل عدد اختيارات", max_legs="أكبر عدد اختيارات")
    @app_commands.choices(profile=[app_commands.Choice(name=v["label"], value=k) for k, v in CARDS.PROFILES.items()])
    async def slim_kaart_builder(i: discord.Interaction,
                                 target_odds: app_commands.Range[float, 1.5, 100000.0] = 20.0,
                                 profile: app_commands.Choice[str] | None = None,
                                 min_legs: app_commands.Range[int, 1, 20] = 2,
                                 max_legs: app_commands.Range[int, 1, 20] = 10):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        if max_legs < min_legs:
            return await i.followup.send("أكبر عدد اختيارات لازم يكون أكبر أو يساوي أقل عدد.")
        await refresh_betting_inputs(bot, days=3)
        name = profile.value if profile else "balanced"
        try:
            with session_scope() as s:
                candidates = S.build_candidates(s, max_age_hours=settings_().max_data_age_hours)
                card = CARDS.build(candidates, float(target_odds), name, int(min_legs), int(max_legs),
                                   max_age_hours=settings_().max_data_age_hours)
                embed = card_embed(card, float(target_odds), name, len(candidates))
        except (SQLAlchemyError, ValueError):
            return await i.followup.send("⚠️ تعذر بناء البطاقة. راجع /debugdata.")
        await i.followup.send(embed=embed)

    @bot.tree.command(name="daily_elite", description="أقوى اختيارات اليوم عبر كل الدوريات مع فلتر احتمال اختياري")
    @app_commands.describe(days="عدد الأيام القادمة (افتراضي 1)", limit="أكبر عدد اختيارات",
                           min_probability="أقل احتمال تحفظي مقبول بالمئة (مثلاً 85)")
    async def daily_elite(i: discord.Interaction, days: app_commands.Range[int, 1, 3] = 1,
                          limit: app_commands.Range[int, 1, 25] = 10,
                          min_probability: app_commands.Range[int, 0, 99] = 0):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        await refresh_betting_inputs(bot, days=days)
        cfg = settings_()
        try:
            with session_scope() as s:
                rows = S.intelligence_scan(s, days=days, max_age_hours=cfg.max_data_age_hours, mode="probability")
                threshold = (min_probability / 100) if min_probability else cfg.strongest_min_probability
                picks = S.strongest_picks(rows, "probability", int(limit),
                                          min_reliability_score=cfg.strongest_min_score,
                                          min_conservative_ev=cfg.strongest_min_conservative_ev,
                                          min_conservative_probability=threshold)
                if not picks:
                    return await send_text(i, daily_elite_empty(rows, threshold, int(limit)))
                TR.record_picks(s, picks, "daily", "probability")
                cards_text = [render_pick(n, row) for n, row in enumerate(picks, 1)]
                stats_line = TR.summary_line(TR.summary(s, 30))
                embed = daily_elite_embed(cards_text, threshold, len(rows), len(picks), int(limit), stats_line)
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذر فحص المباريات. راجع /debugdata.")
        await i.followup.send(embed=embed)

    @bot.tree.command(name="league_monitor", description="مراقبة كل الدوريات: فرق أنماطها أقوى من الصدفة إحصائياً")
    @app_commands.describe(league="اسم الدوري (اختياري)", limit="عدد الأنماط المعروضة")
    async def league_monitor(i: discord.Interaction, league: str | None = None,
                             limit: app_commands.Range[int, 1, 20] = 12):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        try:
            with session_scope() as s:
                found = PAT.scan(s, league=league)
                embed = patterns_embed(found, int(limit), league)
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت قراءة النتائج المخزنة. راجع /debugdata.")
        await i.followup.send(embed=embed)

    @bot.tree.command(name="steam", description="حركات السعر المفاجئة في الخط الحاد (Pinnacle) وسجل تنبيهاتها")
    @app_commands.describe(hours="ابحث عن الحركات خلال آخر كم ساعة (افتراضي 6)")
    async def steam_cmd(i: discord.Interaction, hours: app_commands.Range[int, 1, 48] = 6):
        if not allowed(i):
            return await deny(i)
        await i.response.defer(thinking=True)
        cfg = settings_()
        try:
            with session_scope() as s:
                STEAM.settle_alerts(s)
                rows = STEAM.scan(s, window_hours=max(float(hours), cfg.steam_window_hours),
                                  fresh_minutes=hours * 60, min_delta=cfg.steam_min_move)
                lines = [steam_line(row["fixture"], row["move"]) for row in rows[:10]]
                stats = STEAM.summary(s, 30)
        except SQLAlchemyError:
            return await i.followup.send("⚠️ تعذرت قراءة الأسعار المخزنة. راجع /debugdata.")
        await i.followup.send(embed=steam_summary_embed(lines, stats, hours, cfg.steam_min_move))


    @bot.tree.command(name="oddscalc", description="هامش الشركة والاحتمالات والأسعار العادلة لأي سوق")
    @app_commands.describe(odds1="السعر الأول", odds2="السعر الثاني", odds3="السعر الثالث (اختياري لسوق 1X2)")
    async def oddscalc(i: discord.Interaction, odds1: app_commands.Range[float, 1.01, 1000.0],
                       odds2: app_commands.Range[float, 1.01, 1000.0],
                       odds3: app_commands.Range[float, 1.01, 1000.0] | None = None):
        if not allowed(i):
            return await deny(i)
        prices = [odds1, odds2] + ([odds3] if odds3 else [])
        shin, z = MK.shin_probabilities(prices)
        proportional = remove_margin(prices)
        names = ["1", "X", "2"] if len(prices) == 3 else ["الأول", "الثاني"]
        lines = [f"🧮 **حاسبة الأسعار** · هامش الشركة **{margin(prices):.2%}**"
                 + (" · ⚠️ مجموع الاحتمالات أقل من 100% (مراجحة)" if margin(prices) < 0 else "")]
        for name, price, p_shin, p_prop in zip(names, prices, shin, proportional):
            lines.append(f"• {name} @ {price:.2f}: ضمني {1 / price:.1%} · عادل (Shin) **{p_shin:.1%}** → {1 / p_shin:.2f}"
                         f" · (نسبي {p_prop:.1%})")
        lines.append(f"مؤشر Shin للمعلومات الداخلية z = {z:.3f}. طريقة Shin تصحح تحيز المرشح/المستبعد.")
        await i.response.send_message("\n".join(lines))

    @bot.tree.command(name="stakecalc", description="القيمة المتوقعة ومعيار كيلي وحجم رهان آمن")
    @app_commands.describe(odds="السعر العشري", probability="احتمالك التقديري بالنسبة المئوية",
                           bankroll="رأس المال (اختياري)", kelly="نسبة كيلي المستخدمة (افتراضي 0.25)")
    async def stakecalc(i: discord.Interaction, odds: app_commands.Range[float, 1.01, 1000.0],
                        probability: app_commands.Range[float, 0.1, 99.9],
                        bankroll: app_commands.Range[float, 0.0, 100_000_000.0] = 0.0,
                        kelly: app_commands.Range[float, 0.05, 1.0] = 0.25):
        if not allowed(i):
            return await deny(i)
        p = probability / 100
        ev = p * odds - 1
        full = kelly_fraction(p, odds, cap=1.0)
        fraction = min(full * kelly, 0.05)
        lines = [f"🧮 **حاسبة الرهان** @ {odds:.2f} باحتمال {p:.1%}",
                 f"• احتمال التعادل (Break-even): {1 / odds:.1%} · السعر العادل لاحتمالك: {1 / p:.2f}",
                 f"• القيمة المتوقعة لكل وحدة: **{ev:+.1%}**",
                 f"• كيلي الكامل: {full:.2%} · كيلي × {kelly:g} (بسقف 5%): **{fraction:.2%}** من رأس المال"]
        if bankroll:
            lines.append(f"• المبلغ المقترح: **{bankroll * fraction:.2f}** من {bankroll:.2f}")
        if ev <= 0:
            lines.append("⚠️ القيمة المتوقعة غير موجبة: الحساب لا يقترح أي رهان.")
        lines.append("كيلي حساس جداً لخطأ تقدير الاحتمال؛ لذلك يُستخدم جزء صغير منه فقط.\n" + WARNING["ar"])
        await i.response.send_message("\n".join(lines))

    # ------------------------------------------------------------------
    # Full synchronisation (admins)
    # ------------------------------------------------------------------
    @bot.tree.command(name="dashboard", description="رابط صفحة الأداء على الويب (للمشرفين، يظهر لك وحدك)")
    async def dashboard(i: discord.Interaction):
        if not is_admin(i):
            return await i.response.send_message("🔒 رابط صفحة الأداء متاح فقط للأرقام المحددة في DISCORD_ALLOWED_USER_IDS.",
                                                 ephemeral=True)
        await i.response.send_message(dashboard_text(), ephemeral=True)

    @bot.tree.command(name="syncall", description="مزامنة شاملة: نتائج وأسعار إغلاق وأسعار وElo (للمشرفين)")
    async def syncall(i: discord.Interaction, include_history: bool = True):
        if not is_admin(i):
            return await i.response.send_message("🔒 المزامنة الشاملة متاحة فقط للأرقام المحددة في DISCORD_ALLOWED_USER_IDS.",
                                                 ephemeral=True)
        await i.response.defer(ephemeral=True, thinking=True)
        from football_hunter.sync import full_sync
        try:
            lines = await full_sync(bot, history=include_history)
        except SQLAlchemyError:
            return await i.followup.send("⚠️ فشلت المزامنة بسبب قاعدة البيانات. راجع DATABASE_URL.", ephemeral=True)
        await i.followup.send(("🔄 **نتيجة المزامنة الشاملة**\n" + "\n".join(lines))[:1990], ephemeral=True)


def _parse_start(value) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)) or str(value).isdigit():
            number = float(value)
            return datetime.fromtimestamp(number / 1000 if number > 1e11 else number, timezone.utc)
        text = str(value).replace("Z", "+00:00").replace(" ", "T", 1)
        parsed = datetime.fromisoformat(text)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def market_embed(fx, analysis: dict) -> discord.Embed:
    title = f"📈 عمق السوق — {fx.home_team.name} × {fx.away_team.name}"
    if not analysis["markets"]:
        embed = discord.Embed(title=title, description="لا توجد أسعار حديثة كاملة لهذه المباراة من المصادر المضبوطة.",
                              color=discord.Color.dark_grey())
        embed.set_footer(text="فعّل PinnFeed أو The Odds API أو football-data.co.uk ثم /syncall.")
        return embed
    freshest = analysis.get("freshest_hours")
    desc = (f"الشركات: {len(analysis['books'])} ({'، '.join(analysis['books'][:8])})\n"
            f"جودة معلومات السوق: **{analysis['quality']}/100**"
            + (f" · أحدث سعر قبل {freshest:.1f} ساعة" if freshest is not None else ""))
    embed = discord.Embed(title=title, description=desc[:4000], color=discord.Color.green())
    order = [m for m in MARKET_ORDER if m in analysis["markets"]] + [m for m in analysis["markets"] if m not in MARKET_ORDER]
    for market in order[:8]:
        data = analysis["markets"][market]
        lines = []
        for sel, row in data["selections"].items():
            reference = row["sharp"] if row["sharp"] is not None else row["consensus"]
            text = f"**{SEL_LABELS.get(sel, sel)}** عادل {reference:.1%} ({1 / reference:.2f})"
            if row["best_odds"]:
                text += f" · أفضل {row['best_odds']:.2f} {row['best_book']}"
                ev = row["ev_vs_sharp"] if row["ev_vs_sharp"] is not None else row["ev_vs_consensus"]
                if ev is not None:
                    text += f" · EV {ev:+.1%}"
            if row["movement"] and row["movement"]["direction"] != "stable":
                text += f" · {MOVE_EMOJI[row['movement']['direction']]} {row['movement']['probability_delta']:+.1%}"
            lines.append(text)
        footer = f"شركات {data['n_books']}" + (" · فيها شركة حادة" if data["has_sharp"] else "")
        if data["lowest_overround"] is not None:
            footer += f" · أقل هامش {data['lowest_overround']:.1%}"
        if data["arbitrage"]:
            footer += f" · ♻️ مراجحة {data['arbitrage']['profit']:+.2%}"
        embed.add_field(name=market_label(market), value=_clip("\n".join(lines + [footer])), inline=False)
    embed.set_footer(text="الاحتمال العادل بطريقة Shin بعد إزالة الهامش؛ الخط الحاد له الأولوية. ليست نصيحة مراهنة.")
    return embed


def webextract_embed(report) -> discord.Embed:
    from football_hunter.web.extractor import BLOCK_MESSAGES
    color = discord.Color.green() if report.ok else discord.Color.red()
    embed = discord.Embed(title="🕵️ المستخرج الذكي", description=f"{report.final_url}"[:300], color=color)
    if not report.ok:
        embed.add_field(name="النتيجة", value=_clip(BLOCK_MESSAGES.get(report.blocked, report.blocked or "")
                                                     + (f"\n{report.detail}" if report.detail else "")), inline=False)
        embed.set_footer(text="لا يتم تجاوز تسجيل الدخول أو الحماية أو robots.txt.")
        return embed
    embed.add_field(name="المصدر", value=_clip(
        f"العنوان: {report.title[:150] or '—'}\nHTTP {report.status} · {report.size:,} بايت · الترميز {report.encoding}\n"
        f"موثوقية المصدر: **{report.reliability}/100** · بصمة المحتوى `{report.content_hash}`"), inline=False)
    layers = " · ".join(f"{k}: {v}" for k, v in report.layers.items()) or "لا شيء"
    embed.add_field(name="🔓 طبقات البيانات المفكوكة", value=_clip(layers), inline=False)
    if report.events:
        embed.add_field(name=f"⚽ مباريات مكتشفة ({len(report.events)})", value=_clip("\n".join(
            f"• {e['home']} × {e['away']}" + (f" · {e['start']}" if e.get("start") else "")
            + (f" · {e['competition']}" if e.get("competition") else "") for e in report.events[:10])), inline=False)
    if report.odds:
        embed.add_field(name=f"💹 أسعار مكتشفة ({len(report.odds)})", value=_clip("\n".join(
            f"• {o['selection']} @ {o['odds']:.2f}" + (f" ({o['market']})" if o.get("market") else "")
            for o in report.odds[:10])), inline=False)
    if report.tables:
        first = report.tables[0]
        embed.add_field(name=f"📊 جداول ({len(report.tables)})", value=_clip(
            "الأعمدة: " + " | ".join(first["columns"][:8]) + f"\nعدد الصفوف: {first['n_rows']}"), inline=False)
    if report.notes:
        embed.add_field(name="ملاحظات", value=_clip("\n".join(report.notes)), inline=False)
    embed.set_footer(text="بيانات عامة مفكوكة الترميز مع مصدرها وبصمتها؛ تحقق منها قبل الاعتماد. الملف المرفق يحوي كل البيانات.")
    return embed


def alert_marker(row: dict) -> str:
    e = row["evaluation"]
    return f"ELITE:{min(row['group'])}:{e.market}:{e.selection}"


def daily_marker(day) -> str:
    return f"DAILY-ELITE:{day:%Y-%m-%d}"


async def publish_daily_elite(bot, channel, now: datetime | None = None) -> int:
    """Post the day's elite picks once; the channel's own history prevents a repeat.

    Returns the number of selections posted, or 0 when the day is already covered or
    nothing clears the filters — an empty day is a real answer, never padded.
    """
    cfg = get_settings()
    now = now or datetime.now(timezone.utc)
    marker = daily_marker(now.astimezone(S.AMSTERDAM).date())
    async for message in channel.history(limit=60):
        if message.author == bot.user and any(marker in (e.footer.text or "") for e in message.embeds):
            return 0  # already posted today
    threshold = (cfg.daily_elite_min_probability / 100) if cfg.daily_elite_min_probability \
        else cfg.strongest_min_probability
    limit = max(1, int(cfg.daily_elite_limit))
    with session_scope() as s:
        rows = S.intelligence_scan(s, days=1, max_age_hours=cfg.max_data_age_hours, mode="probability")
        picks = S.strongest_picks(rows, "probability", limit,
                                  min_reliability_score=cfg.strongest_min_score,
                                  min_conservative_ev=cfg.strongest_min_conservative_ev,
                                  min_conservative_probability=threshold)
        if not picks:
            return 0
        TR.record_picks(s, picks, "daily", "probability")
        cards_text = [render_pick(n, row) for n, row in enumerate(picks, 1)]
        embed = daily_elite_embed(cards_text, threshold, len(rows), len(picks), limit,
                                  TR.summary_line(TR.summary(s, 30)))
    embed.set_footer(text=f"{marker} · احتمالات مبنية على بيانات عامة. لا توجد نتائج مضمونة.")
    await channel.send(embed=embed)
    return len(cards_text)


async def publish_elite_alerts(bot, channel, limit: int = 5) -> int:
    """Post newly-qualified elite selections once; channel history prevents restart duplicates."""
    cfg = get_settings()
    with session_scope() as s:
        rows = S.intelligence_scan(s, days=2, max_age_hours=cfg.max_data_age_hours)
        picks = [row for row in S.strongest_picks(rows, "balanced", 10, min_reliability_score=80,
                                                  min_conservative_ev=cfg.strongest_min_conservative_ev)
                 if row["evaluation"].score >= 80]
        rendered = [(alert_marker(row), render_pick(n, row)) for n, row in enumerate(picks, 1)]
        TR.record_picks(s, picks, "alert", "balanced")
    if not rendered:
        return 0
    seen = set()
    async for message in channel.history(limit=200):
        if message.author == bot.user:
            for embed in message.embeds:
                seen.add((embed.footer.text or "").split(" · ")[0])
    posted = 0
    for marker, text in rendered:
        if marker in seen or posted >= limit:
            continue
        embed = discord.Embed(title="💎 تنبيه نخبة — محرك الدمج", description=text[:4000], color=discord.Color.gold())
        embed.set_footer(text=f"{marker} · احتمالات وليست ضمانات؛ القرار والرهان يدويان.")
        await channel.send(embed=embed)
        posted += 1
    return posted


def _rate(block: dict) -> str:
    parts = [f"{block['settled']} محسوم"]
    if block["hit_rate"] is not None:
        parts.append(f"فوز {block['hit_rate']:.0%}")
    if block["roi"] is not None:
        parts.append(f"ROI {block['roi']:+.1%}")
    if block["avg_clv"] is not None:
        parts.append(f"CLV {block['avg_clv']:+.1%}")
    return " · ".join(parts)


def _loss_line(block: dict | None, enabled: bool = True) -> str:
    if not block or not block.get("n"):
        return "لا توجد بيانات كافية بعد."
    lines = [f"قبل التصحيح: {block['raw']:.4f} · بعد التصحيح: **{block['calibrated']:.4f}**"
             + (" ✅ مفعّل" if enabled else " ⏸️ غير مفعّل (لم يحسّن النتائج في الاختبار)")]
    if block.get("market") is not None:
        gap = block["model_on_market_subset"] - block["market"]
        verdict = "السوق أدق" if gap > 0.002 else "النموذج أدق" if gap < -0.002 else "متقاربان"
        lines.append(f"سعر الإغلاق في السوق: {block['market']:.4f} على {block['market_n']} مباراة → **{verdict}**")
    lines.append(f"({block['n']} مباراة اختبار · الرقم = متوسط الخطأ اللوغاريتمي، الأقل أفضل)")
    return "\n".join(lines)


def accuracy_embed(info: dict) -> discord.Embed:
    report = info.get("report") or {}
    embed = discord.Embed(title="🎯 دقة نموذج الأهداف على نتائج حقيقية", color=discord.Color.teal(), description=(
        "كل توقع هنا صُنع من المباريات التي سبقته فقط، ثم قورن بالنتيجة الفعلية. "
        "التصحيح يُتعلَّم من الجزء الأقدم ويُختبر على الأحدث، فلا غش في الاختبار."))
    if not report.get("test"):
        embed.add_field(name="لا توجد بيانات كافية بعد", value=(
            "يحتاج النموذج إلى نحو 150 مباراة منتهية في الدوري الواحد. شغّل /syncall لاستيراد التاريخ."), inline=False)
        return embed
    with_shots = info.get("with_shots", 0)
    matches = info.get("matches", 0)
    data_lines = [f"{matches} مباراة منتهية في {info.get('leagues', 0)} دوري · منها {with_shots} بإحصاء "
                  f"التسديدات على المرمى ({with_shots / max(1, matches):.0%})",
                  f"توقعات مختبرة: {info.get('samples', 0)} (تعلّم {report['train']} · اختبار {report['test']})"]
    embed.add_field(name="📊 البيانات", value=_clip("\n".join(data_lines)), inline=False)
    calibrator = info.get("calibrator")
    on = calibrator.enabled if calibrator is not None else (lambda market: True)
    embed.add_field(name="⚽ نتيجة المباراة 1X2", value=_clip(_loss_line(report.get("1X2"), on("1X2"))), inline=False)
    embed.add_field(name="🥅 أكثر/أقل من 2.5 هدف", value=_clip(_loss_line(report.get("OU2.5"), on("OU2.5"))),
                    inline=False)
    bins = report.get("home_bins") or []
    if bins:
        rows = [f"النموذج {cal:.0%} (قبل التصحيح {raw:.0%}) ← فاز فعلاً {actual:.0%}" if on("1X2")
                else f"النموذج {raw:.0%} ← فاز فعلاً {actual:.0%}" for cal, raw, actual, _ in bins]
        embed.add_field(name="📏 المعايرة: عندما يقول النموذج إن صاحب الأرض سيفوز بنسبة…", value=_clip("\n".join(rows)),
                        inline=False)
    embed.add_field(name="🧭 ماذا يعني هذا؟", value=_clip(
        "النموذج يعطي وزناً أكبر للمباريات الأحدث ويستعمل التسديدات على المرمى، ثم تُصحَّح احتمالاته تلقائياً. "
        "سعر الإغلاق في السوق ما زال المرجع الأدق، لذلك يعطيه محرك الدمج الوزن الأكبر، "
        "ويبقى النموذج إشارة مساعدة تُستعمل للتأكيد والفلترة."), inline=False)
    embed.set_footer(text="يُعاد الحساب تلقائياً كلما وصلت نتائج جديدة.")
    return embed


def selection_text(fx, market: str, selection: str) -> str:
    """Readable pick: the team's name for 1X2, the goal line for totals."""
    if market == "1X2":
        return {"home": f"فوز {fx.home_team.name}", "away": f"فوز {fx.away_team.name}"}.get(selection, "تعادل")
    if market.startswith("OU"):
        return f"{'أكثر' if selection == 'over' else 'أقل'} من {market[2:]} هدف"
    if market == "BTTS":
        return "الفريقان يسجلان" if selection == "yes" else "لا يسجل الفريقان معاً"
    return f"{market_label(market)} {SEL_LABELS.get(selection, selection)}"


def steam_line(fx, move) -> str:
    lag = ""
    if move.lag:
        price, book, age = move.lag
        lag = f" · 💡 {book} ما زال {price:.2f} (قيمة {move.lag_ev:+.1%}، عمر السعر {_age(age)})"
    return (f"🔥 **{fx.home_team.name} × {fx.away_team.name}** · #{fx.id} · {kickoff_text(fx)}\n"
            f"   {selection_text(fx, move.market, move.selection)}: "
            f"{move.book} {move.price_before:.2f} ← **{move.price_now:.2f}** · الاحتمال {move.prob_before:.0%} ← "
            f"**{move.prob_now:.0%}** ({move.delta * 100:+.1f} نقطة){lag}")


def _age(hours: float) -> str:
    return f"{hours * 60:.0f} دقيقة" if hours < 1 else f"{hours:.1f} ساعة"


def steam_marker(alert) -> str:
    return f"STEAM:{alert.fixture_id}:{alert.market}:{alert.selection}:{alert.level}"


def steam_embed(alert, fx, move, news: list | None = None, previous_level: int | None = None) -> discord.Embed:
    level = "🔥" * max(1, min(3, alert.level))
    title = f"{level} حركة سعر مفاجئة" + (" — الحركة مستمرة" if previous_level else "")
    hours_left = (S._utc(fx.kickoff) - datetime.now(timezone.utc)).total_seconds() / 3600
    lines = [f"**{fx.home_team.name} × {fx.away_team.name}** · #{fx.id}"
             + (f" · {fx.league.name}" if fx.league else "")
             + f" · {kickoff_text(fx)} (بعد {max(0.0, hours_left):.1f} ساعة)",
             f"الاختيار: **{selection_text(fx, move.market, move.selection)}**",
             f"سعر {move.book}: {move.price_before:.2f} ← **{move.price_now:.2f}**"
             f" (القديم منذ {S._utc(move.reference_at).astimezone(S.AMSTERDAM):%H:%M}"
             f"، الجديد منذ {S._utc(move.moved_at).astimezone(S.AMSTERDAM):%H:%M})",
             f"الاحتمال العادل: {move.prob_before:.0%} ← **{move.prob_now:.0%}** ({move.delta * 100:+.1f} نقطة)"]
    if move.lag:
        price, book, age = move.lag
        lines.append(f"💡 شركة لم تلحق بعد: **{book} {price:.2f}** · قيمة متوقعة {move.lag_ev:+.1%} مقابل الخط الجديد"
                     f" · عمر السعر {_age(age)} — تأكد منه قبل أي قرار")
    else:
        lines.append("لا توجد شركة مخزنة ما زالت فوق الخط الجديد.")
    if news:
        lines.append("📰 عناوين حديثة قد تفسّر الحركة (غير مؤكدة):")
        lines += [f"• {item.title[:140]} — {item.source}" for item in news[:2]]
    embed = discord.Embed(title=title, description="\n".join(lines)[:4000], color=discord.Color.orange())
    embed.set_footer(text=f"{steam_marker(alert)} · حركة السعر معلومة وليست ضماناً؛ القرار والرهان يدويان.")
    return embed


def steam_summary_embed(lines: list[str], stats: dict, hours: int, min_move: float) -> discord.Embed:
    embed = discord.Embed(title="🔥 حركات السعر المفاجئة (الخط الحاد)", color=discord.Color.orange(), description=(
        f"ارتفاع الاحتمال العادل لاختيار بـ{min_move * 100:.0f} نقاط أو أكثر في سعر شركة حادة مثل Pinnacle، "
        "وغالباً يعني وصول مال أو معلومة (إصابة، تشكيلة) قبل انتشارها."))
    embed.add_field(name=f"الآن (آخر {hours} ساعة)", value=_clip("\n".join(lines) if lines else (
        "لا توجد حركات مفاجئة حالياً. الحركة تُحسب من الأسعار المخزنة، فتظهر بعد تحديثين على الأقل للسعر الحاد.")),
        inline=False)
    if not stats["total"]:
        embed.add_field(name="📒 سجل التنبيهات", value="لا توجد تنبيهات مسجلة بعد. كل تنبيه يُحفظ ويُقيَّم بعد المباراة.",
                        inline=False)
    else:
        rows = [f"التنبيهات: {stats['total']} · محسومة {stats['settled']} · بانتظار النتيجة {stats['pending']}"]
        if stats["hit_rate"] is not None:
            lo, hi = stats["hit_ci"]
            rows.append(f"فاز الاختيار في **{stats['hit_rate']:.0%}** (نطاق {lo:.0%}–{hi:.0%})"
                        f" مقابل {stats['expected']:.0%} يتوقعها السعر بعد الحركة")
        if stats["continued"] is not None:
            rows.append(f"استمر السعر بالنزول حتى البداية في **{stats['continued']:.0%}** وثبت أو استمر في "
                        f"{stats['held']:.0%} (متوسط الحركة بعد التنبيه {stats['avg_after'] * 100:+.1f} نقطة)")
        if stats["lag_clv"] is not None:
            rows.append(f"السعر المتأخر عند الشركات اللينة: CLV {stats['lag_clv']:+.1%} على {stats['lag_n']} تنبيه"
                        + (f" · ROI {stats['lag_roi']:+.1%} على {stats['lag_settled']} محسوم"
                           if stats["lag_roi"] is not None else ""))
        if stats["settled"] < TR.MIN_RELIABLE_SAMPLE:
            rows.append(f"⚠️ العينة صغيرة (أقل من {TR.MIN_RELIABLE_SAMPLE} محسوم)؛ لا تُبنى عليها أحكام بعد.")
        embed.add_field(name="📒 سجل التنبيهات (آخر 30 يوماً)", value=_clip("\n".join(rows)), inline=False)
    embed.set_footer(text="التنبيهات التلقائية تُنشر في STEAM_ALERTS_CHANNEL_ID أو ALERTS_CHANNEL_ID.")
    return embed


async def _steam_news(bot, teams: tuple[str, str]) -> list:
    news = getattr(bot, "news", None)
    if news is None or not getattr(news, "configured", False):
        return []
    cutoff = datetime.now(timezone.utc) - timedelta(hours=36)
    items = []
    for team in teams:
        try:
            found = await asyncio.wait_for(news.team_news(team, max_age_days=2), timeout=10)
        except Exception:  # noqa: BLE001 - news only explains; an alert never waits on it
            continue
        items += [n for n in found if n.published and S._utc(n.published) >= cutoff
                  and {"injury", "suspension", "lineup"} & set(n.categories)]
    return sorted(items, key=lambda n: n.score, reverse=True)


async def publish_steam_alerts(bot, channel, limit: int = 5) -> int:
    """Detect and record fresh steam (once per level), then post it when a channel is set."""
    cfg = get_settings()
    with session_scope() as s:
        rows = STEAM.scan(s, window_hours=cfg.steam_window_hours, min_delta=cfg.steam_min_move)
        added = STEAM.record_alerts(s, rows)
        pending = [(alert.id, row["fixture"].id, row["move"], row.get("previous_level"),
                    (row["fixture"].home_team.name, row["fixture"].away_team.name)) for alert, row in added]
    if channel is None or not pending:
        return 0
    posted = 0
    for alert_id, fixture_id, move, previous_level, teams in pending[:limit]:
        news = await _steam_news(bot, teams)
        with session_scope() as s:
            alert, fx = s.get(D.PriceAlert, alert_id), s.get(D.Fixture, fixture_id)
            embed = (steam_embed(alert, fx, move, news, previous_level)
                     if alert is not None and fx is not None else None)
        if embed is None:
            continue
        await channel.send(embed=embed)
        with session_scope() as s:
            alert = s.get(D.PriceAlert, alert_id)
            if alert is not None:
                alert.posted = True
        posted += 1
    return posted


def dashboard_text() -> str:
    """The page link (with its key) for an admin, or how to switch the page on."""
    from urllib.parse import urlencode

    cfg = get_settings()
    base = (os.getenv("PUBLIC_BASE_URL") or "").strip().rstrip("/")
    domain = (os.getenv("RAILWAY_PUBLIC_DOMAIN") or "").strip()
    if not base and domain:
        base = f"https://{domain}"
    token = (cfg.performance_page_token or "").strip()
    if not cfg.performance_page_public and len(token) < 16:
        return ("🌐 صفحة الأداء غير مفعّلة. أضف في Railway المتغير `PERFORMANCE_PAGE_TOKEN` بقيمة عشوائية من 16 حرفاً "
                "أو أكثر، ثم افتح الصفحة بالأمر نفسه.")
    if not base:
        return ("🌐 الصفحة مفعّلة على المسار `/performance`، لكن لا يوجد نطاق عام معروف. أنشئ نطاقاً للخدمة في Railway "
                "أو اضبط `PUBLIC_BASE_URL`.")
    link = f"{base}/performance" + ("" if cfg.performance_page_public else "?" + urlencode({"key": token}))
    return (f"🌐 **صفحة الأداء:** {link}\n"
            "سجل الاختيارات ومنحنى الربح وتنبيهات حركة السعر ودقة النموذج وحالة المصادر، وتتحدث كل 10 دقائق."
            + ("" if cfg.performance_page_public else "\n🔑 الرابط يحتوي مفتاح الصفحة؛ لا تشاركه علناً."))


def correct_score_embed(fx, pred: dict, report: dict) -> discord.Embed:
    home, away = fx.home_team.name, fx.away_team.name
    embed = discord.Embed(title=f"🔢 النتائج الدقيقة — {home} × {away}", color=discord.Color.purple(),
                          description=f"#{fx.id} · {kickoff_text(fx)}"
                                      + (f" · {fx.league.name}" if fx.league else ""))
    rows = []
    for n, row in enumerate(report["top_scores"], 1):
        gap = abs(row["exact_probability"] - row["simulated_probability"])
        flag = "" if gap <= 0.005 else " ⚠️"
        lo, hi = SIM.wilson_interval(row["simulated_probability"], report["simulations"])
        miss = 1.0 - row["exact_probability"]
        rows.append(f"**{n}. {row['score']}** — {row['exact_probability']:.1%}"
                    f" · عدم التحقق {miss:.1%}"
                    f" · نطاق المحاكاة 95% {lo:.1%}–{hi:.1%}{flag}")
    embed.add_field(name="🎯 أرجح النتائج", value=_clip("\n".join(rows)), inline=False)
    leaders = report.get("player_shot_leaders") or {}
    for side, team_name in (("home", home), ("away", away)):
        players = leaders.get(side) or []
        value = "\\n".join(
            f"{item['player']} — {item['shots_on_target']} تسديدة على المرمى"
            for item in players
        ) or "بيانات اللاعبين غير متوفرة لهذه المباراة."
        embed.add_field(name=f"🎯 أبرز مسددي {team_name}", value=_clip(value), inline=True)
    out = report["outcomes"]
    embed.add_field(name="📊 من نفس النموذج", value=_clip(
        f"الأهداف المتوقعة: {home} {report['expected_goals_home']:.2f} — {away} {report['expected_goals_away']:.2f}\n"
        f"1 {out['home']['exact']:.0%} · X {out['draw']['exact']:.0%} · 2 {out['away']['exact']:.0%}\n"
        f"الفريقان يسجلان {report['btts_yes']['exact']:.0%} · أكثر من 2.5 هدف {report['over_2_5']['exact']:.0%}"),
        inline=False)
    note = "⚠️ لا توجد معايرة مستقلة لاحتمالات النتائج الدقيقة؛ المعايرة الحالية تخص الأسواق الأخرى."
    embed.add_field(name="🧪 المحاكاة", value=_clip(
        f"{report['simulations']:,} محاكاة ببذرة ثابتة {report['seed']} (نتائج قابلة للتكرار)\n"
        "المحاكاة تطابق النموذج ولا تضيف معلومة جديدة؛ هي فحص اتساق.\n" + note), inline=False)
    embed.set_footer(text="أرجح نتيجة تبقى احتمالاً صغيراً: حتى الأعلى غالباً تحت 15%. ليست ضماناً.")
    return embed


STAT_TITLES = {"corners": "الركنيات", "cards": "الكروت", "first_half": "أهداف الشوط الأول",
               "second_half": "أهداف الشوط الثاني"}


def team_profile_embed(p: dict, patterns: list) -> discord.Embed:
    embed = discord.Embed(title=f"🧬 ملف الفريق — {p['name']}", color=discord.Color.dark_gold(),
                          description=(f"📐 تصنيف Elo **{p['rating']:.0f}** · المركز #{p['rank']} من "
                                       f"{p['rated_teams']} فريقاً · محسوب من {p['games']} مباراة"
                                       + (f"\n🏆 {p['league']}" if p["league"] else "")))
    f = p["form"]
    embed.add_field(name=f"📋 الشكل في آخر {f['n']} مباراة", value=_clip(
        f"**{f['wins']}ف {f['draws']}ت {f['losses']}خ** · {f['ppg']:.2f} نقطة للمباراة\n"
        f"يسجل {f['gf']:.2f} · يستقبل {f['ga']:.2f} للمباراة\n"
        f"شباك نظيفة {f['clean_sheets']:.0%} · عجز عن التسجيل {f['failed_to_score']:.0%}"), inline=False)
    if p["recent"]:
        rows = []
        for m in p["recent"]:
            mark = "✅" if m["gf"] > m["ga"] else "➖" if m["gf"] == m["ga"] else "❌"
            place = "أرض" if m["home"] else "خارج"
            rows.append(f"{mark} {m['gf']}-{m['ga']} ضد {m['opponent']} ({place})")
        embed.add_field(name="🕒 آخر النتائج", value=_clip("\n".join(rows)), inline=False)
    if p["stats"]:
        rows = []
        for stat, title in STAT_TITLES.items():
            data = p["stats"].get(stat)
            if data:
                average = (f" · معدل الفريق الواحد في الدوري {data['league_average']:.1f}"
                           if data["league_average"] else "")
                rows.append(f"**{title}:** ينتزع {data['produced']:.1f} · يمنح {data['conceded']:.1f}"
                            f" للمباراة{average}")
        if rows:
            embed.add_field(name="📐 أرقام وصفية (من سجله في هذا الدوري)", value=_clip("\n".join(rows)),
                            inline=False)
    if patterns:
        embed.add_field(name="🌍 أنماط أقوى من الصدفة", value=_clip("\n".join(
            f"**{x.label}**{f' ({x.detail})' if x.detail else ''}: {x.hits}/{x.matches} = {x.rate:.0%}"
            f" · معدل الدوري {x.base_rate:.0%} ({x.lift:.1f}×) · احتمال الصدفة {p_value_text(x.p_value)}"
            for x in patterns)), inline=False)
    if p["fixtures"]:
        rows = []
        for item in p["fixtures"]:
            fx, probs = item["fixture"], item["probabilities"]
            line = f"🗓️ {fx.home_team.name} × {fx.away_team.name} · #{fx.id} · {kickoff_text(fx)}"
            if probs.get(("1X2", "home")):
                line += (f"\n   Elo: 1 {probs[('1X2', 'home')]:.0%} · X {probs[('1X2', 'draw')]:.0%}"
                         f" · 2 {probs[('1X2', 'away')]:.0%}")
            rows.append(line)
        embed.add_field(name="📅 المباريات القادمة", value=_clip("\n".join(rows)), inline=False)
    if p["neighbours"]:
        embed.add_field(name="↔️ الأقرب تصنيفاً", value=_clip(
            "، ".join(f"{n} {r:.0f}" for n, r, _ in p["neighbours"])), inline=False)
    embed.set_footer(text="أرقام من النتائج المخزنة. الأنماط صمدت في الماضي ولا تَعِد بالمباراة القادمة.")
    return embed


def learning_embed(d: dict, days: int) -> discord.Embed:
    period = f"آخر {days} يوماً" if days else "كل السجل"
    embed = discord.Embed(title=f"🧠 ذاكرة التعلم — {period}", color=discord.Color.dark_magenta(), description=(
        "رهاناتك التي أكّدتها بعد رفع الصور، مطابَقة بالمباريات المخزنة ومحسومة من النتيجة الحقيقية."))
    if not d["total"]:
        embed.add_field(name="لا يوجد سجل بعد", value=_clip(
            "ارفع صورة تذكرة بـ /upload وراجع ما استُخرج ثم اضغط «تأكيد الحفظ». "
            "بعدها تُطابَق كل مباراة بالنتائج المخزنة ويظهر التحليل هنا."), inline=False)
        return embed
    lines = [f"المحفوظة: {d['total']} · المطابَقة والمحسومة: **{d['graded']}**"]
    if d["unlinked"]:
        lines.append(f"لم تُطابَق بمباراة مخزنة: {d['unlinked']} (اسم غير واضح من الصورة أو دوري غير مغطى)")
    if d["ungradable"]:
        lines.append(f"سوق لا يمكن حسمه من النتيجة: {d['ungradable']}")
    if d["hit_rate"] is not None:
        lines.append(f"نسبة فوزك على المحسومة: **{d['hit_rate']:.0%}** ({d['wins']} من {d['graded']})")
    embed.add_field(name="📊 الخلاصة", value=_clip("\n".join(lines)), inline=False)
    m = d["model"]
    if m["rated"]:
        rows = []
        if m["agreed_hit_rate"] is not None:
            rows.append(f"لما النموذج وافقك (أعطى اختيارك {LEARN.DISAGREE_BELOW:.0%}+): "
                        f"فزت **{m['agreed_hit_rate']:.0%}** من {m['agreed_n']}")
        if m["disagreed_hit_rate"] is not None:
            rows.append(f"لما النموذج خالفك (أقل من {LEARN.DISAGREE_BELOW:.0%}): "
                        f"فزت **{m['disagreed_hit_rate']:.0%}** من {m['disagreed_n']}")
        rows.append("رأي النموذج محسوب من المباريات التي سبقت كل مباراة فقط، فلا تسرُّب من النتيجة.")
        embed.add_field(name="🤖 رأي النموذج وقت المباراة", value=_clip("\n".join(rows)), inline=False)
    if m["warned_losses"]:
        embed.add_field(name="⚠️ خسائر كان النموذج متحفظاً عليها", value=_clip("\n".join(
            f"• {w['match']} — {w['selection']} ({w['market']})"
            + (f" @ {w['odds']:.2f}" if w["odds"] else "")
            + f" · النموذج أعطاه {w['probability']:.0%} · انتهت {w['score'][0]}-{w['score'][1]}"
            for w in m["warned_losses"])), inline=False)
    if d["weak_patterns"]:
        embed.add_field(name="📉 نقاط ضعف متكررة", value=_clip("\n".join("• " + w for w in d["weak_patterns"])),
                        inline=False)
    if d["recent"]:
        embed.add_field(name="🕒 آخر الرهانات المحسومة", value=_clip("\n".join(
            f"{'✅' if r['won'] else '❌'} {r['match']} — {r['selection'] or '؟'}"
            + (f" @ {r['odds']:.2f}" if r["odds"] else "") + f" ({r['score'][0]}-{r['score'][1]})"
            for r in d["recent"])), inline=False)
    if not d["reliable"]:
        embed.add_field(name="⚠️ العينة صغيرة", value=_clip(
            f"{d['graded']} رهاناً محسوماً فقط؛ الأرقام هنا لا تكفي لحكم نهائي. تصبح ذات معنى بعد 30+."),
            inline=False)
    embed.set_footer(text="قراءة OCR تحتاج مراجعتك. لا تُعدَّل أوزان النماذج من صورة — هذه ذاكرة للقارئ.")
    return embed


def deep_match_embeds(fx, b: dict) -> list[discord.Embed]:
    """Two embeds: what the engines estimate, then the market, patterns and verdict.

    Every section states whether it rests on stored facts or on a model estimate, and a
    section with no data says so instead of being dropped silently.
    """
    home, away = fx.home_team.name, fx.away_team.name
    row = b["row"]
    head = discord.Embed(title=f"🔬 فك شفرة المباراة — {home} × {away}", color=discord.Color.dark_purple(),
                         description=f"#{fx.id} · {kickoff_text(fx)}"
                                     + (f" · {fx.league.name}" if fx.league else ""))
    if not b["upcoming"]:
        head.add_field(name="الحالة", value="المباراة ليست قادمة مجدولة، فالتحليل التنبؤي لا ينطبق عليها.",
                       inline=False)
    missing = []
    pred = (row or {}).get("prediction")
    if pred:
        p = pred["markets"]["1X2"]
        sim = SIM.simulate_scorelines(pred["matrix"], simulations=50_000, seed=7, top_n=5)
        scores = "، ".join(f"{r['score']} ({r['exact_probability']:.0%})" for r in sim["top_scores"])
        head.add_field(name="🧮 نموذج الأهداف", value=_clip(
            f"الأهداف المتوقعة: {home} **{pred['xg_home']:.2f}** — {away} **{pred['xg_away']:.2f}**\n"
            f"1 {p['home']:.0%} · X {p['draw']:.0%} · 2 {p['away']:.0%}\n"
            f"أكثر من 2.5: {pred['markets']['OU2.5']['over']:.0%} · "
            f"الفريقان يسجلان: {pred['markets']['BTTS']['yes']:.0%}\n"
            f"أرجح النتائج: {scores}"
            + ("\n📏 الاحتمالات مصحَّحة تلقائياً (/accuracy)" if pred.get("calibrated") else "")), inline=False)
    else:
        missing.append("نموذج الأهداف (نتائج سابقة غير كافية)")
    elo = b["elo"]
    if elo.get(("1X2", "home")):
        head.add_field(name="📐 تصنيف Elo الداخلي", value=_clip(
            f"1 {elo[('1X2', 'home')]:.0%} · X {elo[('1X2', 'draw')]:.0%} · 2 {elo[('1X2', 'away')]:.0%}"),
            inline=False)
    else:
        missing.append("تصنيف Elo (الفريقان يحتاجان 8 مباريات على الأقل)")
    halves = b["halves"]
    if halves:
        bits = []
        for half, title in HALF_TITLES.items():
            data = halves.get(half)
            if data:
                one = data["markets"]["1X2"]
                bits.append(f"{title}: {data['expected_total']:.2f} هدف متوقع · "
                            f"1 {one['home']:.0%} X {one['draw']:.0%} 2 {one['away']:.0%}")
        split = halves.get("split")
        if split and split["first_share"] is not None:
            bits.append(f"التوزيع: أول {split['first_share']:.0%} · ثانٍ {split['second_share']:.0%}")
        head.add_field(name="⏱️ الشوطان", value=_clip("\n".join(bits)), inline=False)
    else:
        missing.append("تحليل الشوطين (لا نتائج شوط أول مخزنة للفريقين)")
    stat_bits = [stat_line(b[k], t) for k, t in (("corners", "ركنيات"), ("cards", "كروت")) if b.get(k)]
    if stat_bits:
        head.add_field(name="📐 ركنيات وكروت (وصفي)", value=_clip("\n".join(stat_bits)), inline=False)
    else:
        missing.append("الركنيات والكروت (غير متوفرة لهذا الدوري)")
    if row and "markets" in row["analysis"]:
        analysis = row["analysis"]
        form = analysis.get("form") or {}
        lines = [f"الموثوقية {analysis['reliability']}/100 · مواجهات مباشرة {analysis['h2h']['n']}"]
        for team in (home, away):
            f = form.get(team)
            if f:
                lines.append(f"{team}: {f['ppg']:.2f} نقطة · يسجل {f['gf']:.2f} · يستقبل {f['ga']:.2f} ({f['n']} م)")
        head.add_field(name="📋 الشكل والمواجهات", value=_clip("\n".join(lines)), inline=False)

    tail = discord.Embed(color=discord.Color.dark_purple())
    market = (row or {}).get("market")
    if market and market["markets"]:
        one = market["markets"].get("1X2")
        lines = [f"الشركات: {len(market['books'])} · جودة السوق {market['quality']}/100"]
        if one:
            ref = "الخط الحاد" if one["has_sharp"] else "الإجماع"
            lines.append(f"{ref}: " + " · ".join(
                f"{SEL_LABELS[k]} {(v['sharp'] or v['consensus']):.0%} (أفضل {v['best_odds']:.2f})"
                for k, v in one["selections"].items() if v["best_odds"]))
            moves = [f"{SEL_LABELS[k]} {MOVE_EMOJI[v['movement']['direction']]}"
                     for k, v in one["selections"].items() if v["movement"] and v["movement"]["direction"] != "stable"]
            if moves:
                lines.append("الحركة: " + " · ".join(moves))
        tail.add_field(name="💹 السوق", value=_clip("\n".join(lines)), inline=False)
    else:
        missing.append("أسعار السوق (لا أسعار حديثة لهذه المباراة)")
    if b["alerts"]:
        tail.add_field(name="🔥 حركات سعر مسجلة", value=_clip("\n".join(
            f"{'🔥' * a.level} {selection_text(fx, a.market, a.selection)}: {a.price_before:.2f} ← {a.price_now:.2f}"
            f" ({a.prob_before:.0%} ← {a.prob_now:.0%})" for a in b["alerts"])), inline=False)
    if b["patterns"]:
        tail.add_field(name="🌍 أنماط مثبتة إحصائياً لهذين الفريقين", value=_clip("\n".join(
            f"**{p.team}** {p.label}{f' ({p.detail})' if p.detail else ''}: {p.rate:.0%} من {p.matches} مباراة"
            f" (معدل الدوري {p.base_rate:.0%})" for p in b["patterns"])), inline=False)
    best = sorted((row or {}).get("evaluations", []), key=lambda e: (e.tier is not None, e.score), reverse=True)[:3]
    if best:
        verdict = []
        for e in best:
            price = f" @ {e.price:.2f}" if e.price else ""
            ev = f" · EV {e.conservative_ev:+.1%}" if e.conservative_ev is not None else ""
            verdict.append(f"{e.tier or '▫️'} **{e.label}**{price} · {e.probability:.0%} "
                           f"(تحفظي {e.conservative:.0%}) · قوة {e.score}{ev} · مصادر {len(e.families)}")
        tail.add_field(name="🏁 الحكم النهائي (محرك الدمج)", value=_clip("\n".join(verdict)), inline=False)
    elif b["upcoming"]:
        tail.add_field(name="🏁 الحكم النهائي", value=_clip(
            "لم يجتز أي اختيار فلاتر الجودة لهذه المباراة. هذه نتيجة صحيحة، لا عطل."), inline=False)
    if missing:
        tail.add_field(name="⚠️ غير متوفر (لم يُخمَّن)", value=_clip("\n".join("• " + m for m in missing)),
                       inline=False)
    tail.set_footer(text="الأرقام المخزنة حقائق؛ الاحتمالات تقديرات نماذج. لا شيء هنا مضمون.")
    return [head, tail]


HALF_TITLES = {"first_half": "⏱️ الشوط الأول", "second_half": "⏱️ الشوط الثاني"}


def halves_embed(fx, halves: dict | None) -> discord.Embed:
    home, away = fx.home_team.name, fx.away_team.name
    embed = discord.Embed(title=f"⚽ تحليل الشوطين — {home} × {away}", color=discord.Color.dark_blue(),
                          description=f"#{fx.id} · {kickoff_text(fx)}"
                                      + (f" · {fx.league.name}" if fx.league else ""))
    if not halves:
        embed.add_field(name="لا توجد بيانات كافية", value=_clip(
            "لم تُجمع نتائج شوط أول كافية لفريقي هذه المباراة. تُستورد مع النتائج من football-data.co.uk "
            "للدوريات المدعومة؛ شغّل /syncall أو انتظر المزامنة التلقائية."), inline=False)
        return embed
    for half, title in HALF_TITLES.items():
        data = halves.get(half)
        if not data:
            continue
        m = data["markets"]
        one = m.get("1X2", {})
        lines = [f"الأهداف المتوقعة داخل الشوط: {home} **{data['expected_home']:.2f}** — "
                 f"{away} **{data['expected_away']:.2f}** (المجموع {data['expected_total']:.2f}"
                 f" · معدل الدوري {data['league_average']:.2f})"]
        if one:
            lines.append(f"نتيجة الشوط: 1 {one['home']:.0%} · X **{one['draw']:.0%}** · 2 {one['away']:.0%}")
        ou = [f"فوق {k[2:]}: {v['over']:.0%}" for k, v in m.items() if k.startswith("OU")]
        if ou:
            lines.append("أهداف الشوط: " + " · ".join(ou))
        if "BTTS" in m:
            lines.append(f"الفريقان يسجلان داخل الشوط: {m['BTTS']['yes']:.0%}")
        embed.add_field(name=title, value=_clip("\n".join(lines)), inline=False)
    split = halves.get("split")
    if split and split["first_share"] is not None:
        busier = "الثاني" if split["busier_half"] == "second" else "الأول"
        embed.add_field(name="⚖️ توزيع الأهداف بين الشوطين", value=_clip(
            f"الشوط الأول **{split['first_share']:.0%}** · الشوط الثاني **{split['second_share']:.0%}**"
            f" → الأكثر أهدافاً متوقعاً: الشوط **{busier}**\n"
            "معظم المباريات تشهد أهدافاً أكثر في الشوط الثاني؛ الفارق هنا محسوب من سجل الفريقين نفسيهما."),
            inline=False)
    embed.set_footer(text="كل شوط مُنمذج وحده من نتائج الشوطين المخزنة. احتمالات وليست ضمانات.")
    return embed


def bookmaker_embed(fx, quotes, analysis: dict, book: str) -> discord.Embed:
    """Prices of one bookmaker against the market consensus and the sharp line."""
    home, away = fx.home_team.name, fx.away_team.name
    embed = discord.Embed(title=f"🏷️ {book} — {home} × {away}", color=discord.Color.blue(),
                          description=f"#{fx.id} · {kickoff_text(fx)}"
                                      + (f" · {fx.league.name}" if fx.league else ""))
    wanted = book.casefold()
    mine = {(q.market, q.selection): q for q in sorted(quotes, key=lambda q: q.captured_at)
            if wanted in (q.bookmaker or "").casefold()}
    if not mine:
        embed.add_field(name=f"⚠️ لا توجد أسعار {book}", value=_clip(
            f"لا يوجد سعر من {book} لهذه المباراة بين الأسعار المخزنة. تصل أسعار {book} عبر The Odds API "
            "لمنطقتي eu/uk فقط، وقد لا تغطي كل المباريات.\n"
            "لن أعرض سعر شركة أخرى على أنه سعر " + book + "."), inline=False)
        embed.set_footer(text="UNIBET DATA UNAVAILABLE" if wanted == "unibet" else f"{book} DATA UNAVAILABLE")
        return embed
    for market in MARKET_ORDER:
        rows = [(sel, q) for (m, sel), q in mine.items() if m == market]
        if not rows:
            continue
        selections = (analysis["markets"].get(market) or {}).get("selections", {})
        lines = []
        for sel, q in sorted(rows):
            info = selections.get(sel, {})
            fair = info.get("sharp") or info.get("consensus")
            best, best_book = info.get("best_odds"), info.get("best_bookmaker")
            edge = (float(q.odds) * fair - 1) if fair else None
            line = f"{SEL_LABELS.get(sel, sel)}: **{float(q.odds):.2f}** (ضمني {1 / float(q.odds):.0%})"
            if fair:
                line += f" · عادل {fair:.0%} → {1 / fair:.2f}"
            if edge is not None:
                line += f" · القيمة **{edge:+.1%}**"
            if best and best_book and best > float(q.odds) + 1e-9:
                line += f" · الأفضل {best:.2f} ({best_book})"
            lines.append(line)
        embed.add_field(name=f"💹 {market_label(market)}", value=_clip("\n".join(lines)), inline=False)
    freshest = max(q.captured_at for q in mine.values())
    embed.set_footer(text=f"آخر سعر مخزن لـ{book}: {S._utc(freshest).astimezone(S.AMSTERDAM):%d/%m %H:%M} · "
                          "القيمة محسوبة مقابل الخط العادل، وليست ضماناً.")
    return embed


def card_embed(card, target: float, profile: str, pool: int) -> discord.Embed:
    label = CARDS.PROFILES[profile]["label"]
    embed = discord.Embed(title=f"🧠 بانية البطاقات الذكية — {label}", color=discord.Color.dark_teal())
    if card is None:
        embed.description = (f"لا توجد اختيارات كافية تمر من فلتر «{label}» الآن (فُحص {pool} ترشيح).\n"
                             "**لن أملأ البطاقة باختيارات ضعيفة لمجرد الوصول للسعر.** جرّب أسلوباً أقل تحفظاً، "
                             "أو انتظر وصول أسعار أحدث، أو شغّل /syncall.")
        return embed
    embed.description = (f"الهدف: **{target:g}** · الناتج: **{card.odds:.2f}**"
                         + ("" if card.reached_target else " ⚠️ لم يُبلغ الهدف بصدق")
                         + f" · {len(card.legs)} اختيارات")
    lines = []
    for n, leg in enumerate(card.legs, 1):
        lines.append(f"**{n}. {leg.match}** · #{leg.fixture_id}\n"
                     f"   {leg.market} {SEL_LABELS.get(leg.selection, leg.selection)} @ **{leg.odds:.2f}**"
                     f" · احتمالنا {leg.prob:.0%} · EV {leg.ev:+.1%}")
    embed.add_field(name="🎟️ الاختيارات", value=_clip("\n".join(lines)), inline=False)
    embed.add_field(name="📊 حساب البطاقة", value=_clip(
        f"احتمال فوز البطاقة كاملة: **{card.probability:.2%}** — أي نحو **1 من {card.one_in:,.0f}** محاولة\n"
        f"السعر العادل لهذا الاحتمال: {card.fair_odds:,.2f} · السعر المعروض: {card.odds:.2f}\n"
        f"القيمة المتوقعة: **{card.expected_value:+.1%}**"), inline=False)
    if not card.reached_target:
        embed.add_field(name="⚠️ لماذا لم يصل للهدف", value=_clip(
            "الاختيارات المؤهلة الحالية لا يصل حاصل ضربها إلى السعر المطلوب. هذا أفضل ما يمكن بناؤه بصدق، "
            "وإضافة اختيارات ضعيفة كانت سترفع السعر وتخفض احتمال الفوز أكثر."), inline=False)
    embed.set_footer(text="السعر الإجمالي هدف سعري وليس توقعاً. كل اختيار إضافي يرفع السعر ويخفض فرصة الفوز.")
    return embed


def daily_elite_empty(rows: list[dict], threshold: float, limit: int) -> str:
    return (f"🏆 **اختيارات النخبة اليومية**\n\nفُحصت {len(rows)} مباراة، ولم يجتز أي اختيار فلتر الاحتمال "
            f"**{threshold:.0%}** مع باقي شروط الجودة.\n\n"
            "**لن أختلق عشرة اختيارات لتعبئة القائمة.** عدم وجود اختيار اليوم نتيجة صحيحة، "
            "وغالباً تكون الأسعار العالية الاحتمال نادرة أو بلا قيمة.\n"
            f"جرّب خفض الاحتمال المطلوب، أو وسّع المدة، أو شغّل /syncall.\n\n{WARNING['ar']}")


def daily_elite_embed(cards_text: list[str], threshold: float, scanned: int, found: int, limit: int,
                      stats_line: str) -> discord.Embed:
    embed = discord.Embed(title="🏆 اختيارات النخبة اليومية", color=discord.Color.gold(), description=(
        f"فُحصت **{scanned}** مباراة · اجتاز **{found}** من أصل {limit} مطلوبة · "
        f"حد الاحتمال التحفظي **{threshold:.0%}**"))
    body, size = [], 0
    for text in cards_text:
        if size + len(text) > 3600:
            break
        body.append(text)
        size += len(text) + 2
    embed.description += "\n\n" + "\n\n".join(body)
    embed.add_field(name="📒 سجل الأداء", value=_clip(stats_line), inline=False)
    embed.add_field(name="ℹ️ ماذا يعني حد 85%؟", value=_clip(
        "هو حد **احتمال** محسوب ومعاير على نتائج حقيقية، وليس نسبة فوز مضمونة. "
        "اختيار باحتمال 85% يُتوقع أن يخسر نحو مرة من كل سبع مرات، وغالباً بسعر منخفض. "
        "كل اختيار هنا يُحفظ في سجل الأداء ويُحسم تلقائياً، فتظهر دقته الحقيقية مع الوقت في /record."),
        inline=False)
    embed.set_footer(text="احتمالات مبنية على بيانات عامة. لا توجد نتائج مضمونة.")
    return embed


def p_value_text(p: float) -> str:
    """A p-value is never exactly zero, so a tiny one is shown as a bound rather than 0.0000."""
    return "< 0.0001" if p < 0.0001 else f"{p:.4f}"


def patterns_embed(found: list, limit: int, league: str | None) -> discord.Embed:
    embed = discord.Embed(title="🌍 مراقبة الدوريات — أنماط أقوى من الصدفة", color=discord.Color.dark_green(),
                          description=("كل نمط هنا تجاوز معدل دوريه نفسه باختبار ذي الحدين الدقيق "
                                       f"(احتمال الصدفة ≤ {PAT.ALPHA:.0%}) وعلى {PAT.MIN_MATCHES}+ مباراة."))
    if not found:
        embed.add_field(name="لا توجد أنماط مؤكدة حالياً", value=_clip(
            "لم يتجاوز أي فريق معدل دوريه بفارق ذي دلالة إحصائية. هذه نتيجة صحيحة وليست عطلاً: "
            "معظم ما يبدو «نمطاً» في مباريات قليلة هو صدفة. يحتاج الفحص نتائج كثيرة، فشغّل /syncall."
            + (f"\nلم يُعثر على دوري باسم «{league}»." if league else "")), inline=False)
        return embed
    for p in PAT.summarise(found, limit):
        detail = f" ({p.detail})" if p.detail else ""
        embed.add_field(
            name=f"{p.team} — {p.label}{detail}",
            value=_clip(f"{p.hits} من {p.matches} مباراة = **{p.rate:.0%}** · معدل الدوري {p.base_rate:.0%} "
                        f"(أعلى بـ{p.lift:.1f}×)\nاحتمال الصدفة {p_value_text(p.p_value)} · {p.league}"),
            inline=False)
    embed.set_footer(text="نمط صمد في الماضي، وليس وعداً بالمباراة القادمة. فحص فرق كثيرة يُظهر بعض الصدف حتماً.")
    return embed


def corners_embed(fx, preds: dict) -> discord.Embed:
    home, away = fx.home_team.name, fx.away_team.name
    embed = discord.Embed(title=f"📐 ركنيات وكروت — {home} × {away}", color=discord.Color.teal(), description=(
        f"#{fx.id} · {kickoff_text(fx)}" + (f" · {fx.league.name}" if fx.league else "")))
    titles = {"corners": "⛳ الركنيات", "cards": "🟨 الكروت (أصفر = 1، أحمر = 2)"}
    shown = False
    for stat, title in titles.items():
        pred = preds.get(stat)
        if not pred:
            continue
        shown = True
        hf, af = pred["home_form"], pred["away_form"]
        lines = [
            f"{home}: ينتزع {hf.produced:.1f} · يمنح {hf.conceded:.1f} للمباراة",
            f"{away}: ينتزع {af.produced:.1f} · يمنح {af.conceded:.1f} للمباراة",
            f"المتوقع: {home} ~{pred['expected_home']:.1f} · {away} ~{pred['expected_away']:.1f} · "
            f"**الإجمالي ~{pred['expected_total']:.1f}** (معدل الدوري {pred['league_average']:.1f})",
            "الأكثر/الأقل: " + " · ".join(f"فوق {line:g}: {p:.0%}" for line, p in pred["over_under"].items()),
        ]
        embed.add_field(name=title, value=_clip("\n".join(lines)), inline=False)
    if not shown:
        embed.add_field(name="لا توجد بيانات كافية", value=(
            "لم تُجمع إحصاءات ركنيات/كروت كافية لفريقي هذه المباراة بعد. تُستورد من football-data.co.uk "
            "للدوريات المدعومة؛ شغّل /syncall أو انتظر المزامنة التلقائية."), inline=False)
    embed.set_footer(text="أرقام وصفية من المعدلات لإغناء التحليل، وليست أفضلية على سوق الرهان.")
    return embed


def record_embed(stats: dict) -> discord.Embed:
    period = f"آخر {stats['days']} يوماً" if stats["days"] else "كل السجل"
    embed = discord.Embed(title=f"📒 سجل أداء البوت — {period}", color=discord.Color.dark_gold(),
                          description=("كل اختيار يُحفظ لحظة نشره بسعره ولا يُعدَّل، ثم يُحسم تلقائياً بعد المباراة. "
                                       "الحساب بوحدة رهان ثابتة."))
    if not stats["total"]:
        embed.add_field(name="لا توجد اختيارات بعد", value=(
            "يبدأ السجل مع أول اختيار من /strongest أو من المزامنة التلقائية كل 6 ساعات. "
            "النتائج تظهر بعد انتهاء المباريات."), inline=False)
        return embed
    lo, hi = stats["hit_ci"]
    lines = [f"الاختيارات: {stats['total']} · محسوم {stats['settled']} · بانتظار النتيجة {stats['pending']}"
             + (f" · ملغى {stats['void']}" if stats["void"] else "")]
    if stats["hit_rate"] is not None:
        lines.append(f"نسبة الفوز: **{stats['hit_rate']:.0%}** (نطاق الثقة {lo:.0%}–{hi:.0%})")
    if stats["roi"] is not None:
        lines.append(f"الربح: **{stats['profit']:+.2f} وحدة** على {stats['priced']} رهان مسعّر · **ROI {stats['roi']:+.1%}**"
                     f" · متوسط السعر {stats['avg_odds']:.2f}")
    embed.add_field(name="📊 الخلاصة", value=_clip("\n".join(lines)), inline=False)
    if stats["avg_clv"] is not None:
        embed.add_field(name="🎯 التفوق على سعر الإغلاق (CLV)", value=_clip(
            f"متوسط CLV: **{stats['avg_clv']:+.1%}** · موجب في {stats['clv_positive']:.0%} من {stats['clv_n']} اختيار\n"
            "CLV الموجب باستمرار هو أقوى دليل على أفضلية حقيقية، حتى لو كان الحظ ضدك على المدى القصير."),
            inline=False)
    tiers = [f"{name}: {_rate(block)}" for name, block in stats["by_tier"].items() if block["total"]]
    if tiers:
        embed.add_field(name="💪 حسب المستوى", value=_clip("\n".join(tiers)), inline=False)
    markets = sorted(stats["by_market"].items(), key=lambda kv: kv[1]["total"], reverse=True)[:6]
    if markets:
        embed.add_field(name="🎯 حسب السوق", value=_clip("\n".join(f"{k}: {_rate(v)}" for k, v in markets)), inline=False)
    recent = []
    for row in stats["recent"][:8]:
        score = f" ({row['score'][0]}-{row['score'][1]})" if row["score"] else ""
        price = f" @ {row['price']:.2f}" if row["price"] else ""
        clv = f" · CLV {row['clv']:+.1%}" if row["clv"] is not None else ""
        recent.append(f"{TR.STATUS_EMOJI.get(row['status'], '•')} {row['match']}{score} — {row['label']}{price}{clv}")
    embed.add_field(name="🕒 آخر الاختيارات", value=_clip("\n".join(recent)), inline=False)
    if not stats["reliable"]:
        embed.add_field(name="⚠️ تنبيه", value=(f"العينة ({stats['settled']} محسوم) أصغر من {TR.MIN_RELIABLE_SAMPLE}؛ "
                                               "لا تُبنى عليها أحكام. الأرقام تصبح ذات معنى بعد 100+ اختيار محسوم."),
                        inline=False)
    embed.set_footer(text="سجل شفاف للتقييم وليس وعداً بأرباح مستقبلية. القمار ينطوي على مخاطر خسارة المال.")
    return embed
