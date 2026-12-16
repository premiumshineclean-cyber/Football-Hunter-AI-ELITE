"""Strict UEFA Champions League high-odds research cards.

Cards are informational only. A 50.0+ combined decimal price is a target, never a
promise of value or a reason to weaken the evidence filters.
"""
from datetime import datetime, timedelta, timezone

import discord

from football_hunter import service as S
from football_hunter.analytics import opportunity as O
from football_hunter.data.providers import age_hours
from football_hunter.db.session import session_scope

UCL_CODES = {"2", "CL"}
TARGET_ODDS = 50.0
MAX_CARD_ODDS = 1000.0
MAX_LEGS = 10
MIN_LEGS = 4
MAX_CARDS = 3
MIN_OVERALL = 62
MIN_RELIABILITY = 65
MIN_SAMPLE = 16
MAX_FIXTURE_AGE_HOURS = 24
MAX_ODDS_AGE_HOURS = 12


def is_champions_league(fixture) -> bool:
    league = fixture.league
    if not league:
        return False
    code = str(league.code).upper()
    name = league.name.casefold()
    return code in UCL_CODES or "champions league" in name


async def refresh_ucl_inputs(bot, start: datetime, end: datetime) -> list[str]:
    errors = []
    if not getattr(bot, "providers", None):
        return ["لا يوجد مصدر مباريات مضبوط."]
    try:
        source_errors, _ = await bot.refresh_fixtures(start, end)
        errors.extend(source_errors or [])
    except Exception as exc:
        errors.append(f"تحديث المباريات فشل ({type(exc).__name__}).")

    odds_providers = getattr(bot, "odds_providers", None) or (
        [bot.odds_provider] if getattr(bot, "odds_provider", None) else [])
    if odds_providers:
        total = 0
        for provider in odds_providers:
            try:
                with session_scope() as session:
                    count, provider_errors = await S.sync_odds(session, provider)
                total += count
                errors.extend(provider_errors)
            except Exception as exc:
                errors.append(f"تحديث أسعار {getattr(provider, 'name', 'المصدر')} فشل ({type(exc).__name__}).")
        if total:
            errors.append(f"تم تحديث {total} سعراً من مصادر الأسعار المضبوطة.")
    else:
        errors.append("لا يوجد مصدر أسعار مضبوط (PINNFEED_KEY أو ODDS_API_KEY أو football-data.co.uk)؛ لا يمكن حساب سعر البطاقة.")
    return errors


def _candidate_rows(session, target_start: datetime, target_end: datetime):
    scans = S.scan_opportunities(
        session,
        days=1,
        league="Champions League",
        now=target_start,
    )
    candidates = []
    rejected = {"old_fixture": 0, "low_quality": 0, "missing_odds": 0, "no_edge": 0}

    for item in scans:
        fx = item["fixture"]
        if not is_champions_league(fx):
            continue
        ko = fx.kickoff if fx.kickoff.tzinfo else fx.kickoff.replace(tzinfo=timezone.utc)
        ko = ko.astimezone(timezone.utc)
        if not (target_start <= ko < target_end):
            continue
        fixture_age = age_hours(fx.fetched_at)
        if fixture_age > MAX_FIXTURE_AGE_HOURS:
            rejected["old_fixture"] += 1
            continue

        analysis = item["analysis"]
        if "markets" not in analysis:
            rejected["low_quality"] += 1
            continue
        odds = S.latest_odds(session, fx.id)

        # Only one strongest, independently researched selection per fixture.
        fixture_candidates = []
        for key, market in analysis["markets"].items():
            spec = O.MARKETS[key]
            quote = odds.get((spec.market, spec.selection))
            if not quote:
                continue
            price, captured_at = quote
            odds_age = age_hours(captured_at)
            if odds_age > MAX_ODDS_AGE_HOURS or not (1.20 <= price <= 8.0):
                continue
            if (market["overall"] < MIN_OVERALL
                    or analysis["reliability"] < MIN_RELIABILITY
                    or market["sample"] < MIN_SAMPLE):
                rejected["low_quality"] += 1
                continue

            lower, upper = market["interval"]
            conservative_probability = min(market["probability"], lower)
            conservative_ev = conservative_probability * price - 1
            # The lower confidence bound must still clear break-even by a margin.
            if conservative_probability <= 0 or conservative_ev < 0.02:
                rejected["no_edge"] += 1
                continue

            fixture_candidates.append({
                "fixture_id": fx.id,
                "match": f"{fx.home_team.name} × {fx.away_team.name}",
                "kickoff": ko,
                "market": market["label"],
                "selection": spec.selection,
                "odds": float(price),
                "probability": float(market["probability"]),
                "conservative_probability": float(conservative_probability),
                "interval": (float(lower), float(upper)),
                "conservative_ev": float(conservative_ev),
                "quality": int(market["overall"]),
                "reliability": int(analysis["reliability"]),
                "sample": int(market["sample"]),
                "reasons": list(market["reasons_for"][:2]),
                "risks": list(market["reasons_against"][:1]) + list(analysis["risks"][:1]) + list(analysis["missing"][:1]),
                "odds_age": float(odds_age),
                "fixture_age": float(fixture_age),
            })

        if fixture_candidates:
            fixture_candidates.sort(
                key=lambda c: (c["conservative_ev"], c["quality"], c["reliability"]),
                reverse=True,
            )
            candidates.append(fixture_candidates[0])
        else:
            rejected["missing_odds"] += 1

    candidates.sort(
        key=lambda c: (c["conservative_ev"], c["quality"], c["reliability"]),
        reverse=True,
    )
    return candidates[:35], len(scans), rejected


def _build_combinations(candidates):
    """Deterministic beam search; never repeats a fixture within one card."""
    states = [{
        "legs": [],
        "odds": 1.0,
        "probability": 1.0,
        "last": -1,
        "used": frozenset(),
    }]
    found = []

    for depth in range(1, MAX_LEGS + 1):
        next_states = []
        for state in states:
            for index in range(state["last"] + 1, len(candidates)):
                candidate = candidates[index]
                if candidate["fixture_id"] in state["used"]:
                    continue
                total_odds = state["odds"] * candidate["odds"]
                if total_odds > MAX_CARD_ODDS:
                    continue
                probability = state["probability"] * candidate["conservative_probability"]
                legs = state["legs"] + [candidate]
                new_state = {
                    "legs": legs,
                    "odds": total_odds,
                    "probability": probability,
                    "last": index,
                    "used": state["used"] | {candidate["fixture_id"]},
                }
                if len(legs) >= MIN_LEGS and total_odds >= TARGET_ODDS:
                    new_state["conservative_ev"] = probability * total_odds - 1
                    new_state["average_quality"] = sum(x["quality"] for x in legs) / len(legs)
                    new_state["average_reliability"] = sum(x["reliability"] for x in legs) / len(legs)
                    found.append(new_state)
                elif depth < MAX_LEGS:
                    next_states.append(new_state)

        next_states.sort(
            key=lambda state: (
                state["probability"] * state["odds"],
                sum(x["quality"] for x in state["legs"]) / len(state["legs"]),
            ),
            reverse=True,
        )
        states = next_states[:300]
        if not states:
            break

    found.sort(
        key=lambda card: (
            card["average_quality"],
            card["average_reliability"],
            card["conservative_ev"],
            card["probability"],
        ),
        reverse=True,
    )

    selected = []
    for card in found:
        ids = {x["fixture_id"] for x in card["legs"]}
        if any(len(ids & {x["fixture_id"] for x in chosen["legs"]}) / min(len(ids), len(chosen["legs"])) > 0.5
               for chosen in selected):
            continue
        selected.append(card)
        if len(selected) >= MAX_CARDS:
            break
    return selected


async def build_ucl_cards(bot, target_date):
    """Refresh and research tomorrow's UCL fixtures, returning only strict 50+ cards."""
    from zoneinfo import ZoneInfo
    amsterdam = ZoneInfo("Europe/Amsterdam")
    start_local = datetime.combine(target_date, datetime.min.time(), amsterdam)
    end_local = start_local + timedelta(days=1)
    start, end = start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)

    errors = await refresh_ucl_inputs(bot, start, end)
    with session_scope() as session:
        candidates, fixture_count, rejected = _candidate_rows(session, start, end)
        cards = _build_combinations(candidates)

    return {
        "date": target_date,
        "cards": cards,
        "candidate_count": len(candidates),
        "fixture_count": fixture_count,
        "rejected": rejected,
        "errors": errors,
    }


def render_ucl_embeds(result):
    from zoneinfo import ZoneInfo
    target_date = result["date"]
    title_date = target_date.strftime("%d-%m-%Y")
    marker = f"UCL-CARDS:{target_date.isoformat()}"

    if not result["cards"]:
        embed = discord.Embed(
            title=f"🏆 بطاقات دوري أبطال أوروبا — {title_date}",
            description="تم فحص مباريات دوري الأبطال فقط. لا نضيف اختيارات ضعيفة لمجرد الوصول إلى سعر 50+.",
            color=discord.Color.gold(),
        )
        rejected = result["rejected"]
        embed.add_field(
            name="لم يتم إنشاء بطاقة",
            value=(
                f"مباريات فُحصت: {result['fixture_count']} · اختيارات مؤهلة: {result['candidate_count']}\n"
                f"مرفوضة بسبب الجودة/العينة: {rejected['low_quality']} · "
                f"السعر أو التحديث: {rejected['missing_odds'] + rejected['old_fixture']} · "
                f"القيمة المحافظة غير كافية: {rejected['no_edge']}\n"
                "لا توجد حالياً تركيبة تجتاز جميع الشروط؛ الأفضل عدم إصدار بطاقة."
            ),
            inline=False,
        )
        if result["errors"]:
            embed.add_field(name="ملاحظات مصادر البيانات", value="؛ ".join(result["errors"][:4])[:1000], inline=False)
        embed.set_footer(text=f"{marker} · توقيت أمستردام · لا يتم تنفيذ أي رهان تلقائياً.")
        return [embed]

    embeds = []
    for index, card in enumerate(result["cards"], 1):
        embed = discord.Embed(
            title=f"🏆 دوري الأبطال — البطاقة {index} ({title_date})",
            description=(
                "اختيارات من مباريات مختلفة فقط. الترتيب مبني على بيانات الفرق التاريخية، "
                "الشكل الحديث، عينة المنافسة، جودة البيانات والسعر المتاح."
            ),
            color=discord.Color.gold(),
        )
        for leg_index, leg in enumerate(card["legs"], 1):
            ko = leg["kickoff"].astimezone(ZoneInfo("Europe/Amsterdam"))
            value = (
                f"**{leg['market']} — {leg['selection']} @ {leg['odds']:.2f}**\n"
                f"الاحتمال {leg['probability']:.0%} · الحد المحافظ {leg['conservative_probability']:.0%} "
                f"· الجودة {leg['quality']}/100 · عينة {leg['sample']}"
            )
            if leg["reasons"]:
                value += "\nسبب الاختيار: " + leg["reasons"][0][:180]
            if leg["risks"]:
                value += "\nتنبيه: " + leg["risks"][0][:140]
            embed.add_field(
                name=f"{leg_index}. {leg['match']} · {ko:%H:%M}",
                value=value[:1024],
                inline=False,
            )
        embed.add_field(
            name="📊 ملخص البطاقة",
            value=(
                f"**السعر الإجمالي: {card['odds']:.2f}**\n"
                f"احتمال مشترك محافظ تقديري: {card['probability']:.2%}\n"
                f"EV محافظ حسابي: {card['conservative_ev']:+.1%} · "
                f"جودة متوسطة: {card['average_quality']:.0f}/100"
            ),
            inline=False,
        )
        embed.set_footer(
            text=f"{marker} · توقيت أمستردام · احتمالات غير مضمونة، ولا يوجد تنفيذ تلقائي للرهان."
        )
        embeds.append(embed)
    return embeds

def register_ucl_command(bot):
    from football_hunter.discord_bot import allowed, deny

    @bot.tree.command(
        name="uclcards",
        description="إنشاء بطاقات 50+ لدوري أبطال أوروبا لمباريات الغد بعد فحص إحصائي صارم",
    )
    async def uclcards(interaction: discord.Interaction):
        if not allowed(interaction):
            return await deny(interaction)
        await interaction.response.defer(thinking=True)
        from zoneinfo import ZoneInfo
        target_date = datetime.now(ZoneInfo("Europe/Amsterdam")).date() + timedelta(days=1)
        try:
            result = await build_ucl_cards(bot, target_date)
            
            for embed in render_ucl_embeds(result):
                await interaction.followup.send(embed=embed)
        except Exception:
            import logging
            logging.getLogger("football_hunter.ucl").exception("manual UCL card generation failed")
            await interaction.followup.send(
                "⚠️ تعذر إنشاء بطاقات دوري الأبطال بسبب خطأ داخلي. راجع سجلات Railway."
            )


async def publish_daily_ucl_cards(bot, channel):
    """Post tomorrow's UCL cards once per local date; channel history prevents restart duplicates."""
    from zoneinfo import ZoneInfo
    target_date = datetime.now(ZoneInfo("Europe/Amsterdam")).date() + timedelta(days=1)
    marker = f"UCL-CARDS:{target_date.isoformat()}"
    async for message in channel.history(limit=100):
        if message.author == bot.user and any(
            marker in (embed.footer.text or "") for embed in message.embeds
        ):
            return False

    result = await build_ucl_cards(bot, target_date)
    
    for embed in render_ucl_embeds(result):
        await channel.send(embed=embed)
    return True
