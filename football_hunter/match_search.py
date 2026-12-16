"""Discord slash command for finding fixtures by team names.

Uses the project's existing providers and database; does not create a second API client.
"""
import re
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from sqlalchemy.exc import SQLAlchemyError

from football_hunter import service as S
from football_hunter.db.session import session_scope


def _normalise(value: str) -> str:
    value = value.casefold().strip()
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    return " ".join(value.split())


def _matches_name(actual: str, requested: str) -> bool:
    actual_n = _normalise(actual)
    requested_n = _normalise(requested)
    return bool(requested_n) and (
        requested_n in actual_n or actual_n in requested_n
    )


def register_match_search(bot):
    @bot.tree.command(
        name="searchmatch",
        description="ابحث عن مباراة باسم الفريق أو اسمي الفريقين",
    )
    @app_commands.describe(
        match_name="مثال: Real Madrid vs Barcelona أو Real Madrid"
    )
    async def searchmatch(
        interaction: discord.Interaction,
        match_name: app_commands.Range[str, 2, 100],
    ):
        from football_hunter.discord_bot import allowed, deny, fixture_line

        if not allowed(interaction):
            return await deny(interaction)

        await interaction.response.defer(thinking=True)

        if not bot.providers:
            return await interaction.followup.send(
                "⚠️ لا يوجد مصدر مباريات مضبوط. أضف "
                "FOOTBALL_DATA_API_KEY في Railway."
            )

        now = datetime.now(timezone.utc)
        start = now - timedelta(days=30)
        end = now + timedelta(days=30)
        refresh_errors = []

        # Refresh a small upcoming window to limit API consumption.
        try:
            errors, _ = await bot.refresh_fixtures(
                now - timedelta(hours=6),
                now + timedelta(days=3),
            )
            refresh_errors.extend(errors or [])
        except Exception as exc:
            refresh_errors.append(
                f"تعذر تحديث البيانات ({type(exc).__name__})"
            )

        parts = re.split(
            r"\s+(?:vs?\.?|ضد|×)\s+",
            match_name.strip(),
            maxsplit=1,
            flags=re.IGNORECASE,
        )
        first = parts[0].strip()
        second = parts[1].strip() if len(parts) > 1 else None

        try:
            with session_scope() as session:
                fixtures = S.fixtures_between(session, start, end)

                found = []
                for fixture in fixtures:
                    home = fixture.home_team.name
                    away = fixture.away_team.name

                    if second:
                        direct = (
                            _matches_name(home, first)
                            and _matches_name(away, second)
                        )
                        reversed_order = (
                            _matches_name(home, second)
                            and _matches_name(away, first)
                        )
                        if direct or reversed_order:
                            found.append(fixture)
                    elif (
                        _matches_name(home, first)
                        or _matches_name(away, first)
                    ):
                        found.append(fixture)

                # Prefer future fixtures, then the most recent past fixtures.
                found.sort(
                    key=lambda fixture: (
                        fixture.kickoff < now,
                        abs((fixture.kickoff - now).total_seconds()),
                    )
                )
                found = found[:10]

                lines = [fixture_line(fixture) for fixture in found]

        except SQLAlchemyError:
            return await interaction.followup.send(
                "⚠️ تعذرت قراءة قاعدة البيانات. تحقق من DATABASE_URL "
                "وسجلات Railway."
            )

        if not lines:
            message = (
                f"🔍 لم أجد مباريات مطابقة لـ **{match_name}** ضمن البيانات "
                "المخزنة خلال آخر 30 يوماً والقادمة خلال 30 يوماً.\n"
                "جرّب كتابة أسماء الفرق بالإنجليزية أو استخدم /today."
            )
            if refresh_errors:
                message += "\n\n🛰️ مشاكل تحديث المصدر: " + "؛ ".join(
                    refresh_errors[:3]
                )
            return await interaction.followup.send(message)

        embed = discord.Embed(
            title="🔎 نتائج البحث عن المباريات",
            description="\n".join(lines)[:4000],
            color=discord.Color.blurple(),
        )
        embed.set_footer(
            text=f"عدد النتائج: {len(found)} · توقيت أمستردام · المصدر: قاعدة بيانات Football Hunter"
        )
        if refresh_errors:
            embed.add_field(
                name="⚠️ ملاحظة حول تحديث البيانات",
                value="؛ ".join(refresh_errors[:3])[:1000],
                inline=False,
            )

        await interaction.followup.send(embed=embed)
