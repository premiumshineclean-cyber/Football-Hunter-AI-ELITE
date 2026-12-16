import dataclasses
import math
from datetime import datetime, timedelta, timezone

from football_hunter import service as S
from football_hunter.analytics import match_stats as MS
from football_hunter.data.providers import FixtureData
from football_hunter.db import models as D
from football_hunter.db.session import session_scope

NOW = datetime(2026, 11, 1, tzinfo=timezone.utc)


def match(home, away, hv, av, days_ago):
    return MS.Match(home, away, hv, av, NOW - timedelta(days=days_ago))


# ------------------------------------------------------------------ pure model
def test_rates_split_produced_and_conceded_with_home_away_averages():
    matches = [match("Alpha", "Beta", 8, 3, k) for k in range(1, 21)]
    rates = MS.fit_rates(matches, now=NOW)
    assert math.isclose(rates.home_avg, 8) and math.isclose(rates.away_avg, 3)
    assert rates.teams["Alpha"].produced > 7 and rates.teams["Beta"].conceded > 7
    assert rates.teams["Beta"].produced < 4  # Beta (away) only ever won 3


def test_recent_matches_weigh_more():
    old = [match("Alpha", "Zeta", 2, 2, 400 + k) for k in range(20)]
    recent = [match("Alpha", "Zeta", 10, 2, 5 + k) for k in range(20)]
    decayed = MS.fit_rates(old + recent, now=NOW)
    flat = MS.fit_rates(old + recent, now=NOW, decay=0)
    assert decayed.teams["Alpha"].produced > flat.teams["Alpha"].produced


def test_expected_needs_enough_matches_for_both_sides():
    matches = [match("Alpha", "Beta", 6, 4, k) for k in range(1, 10)]
    rates = MS.fit_rates(matches, now=NOW)
    assert MS.expected(rates, "Alpha", "Beta") is not None
    assert MS.expected(rates, "Alpha", "Unknown") is None  # unseen team
    thin = MS.fit_rates([match("Gamma", "Delta", 5, 5, 1)], now=NOW)
    assert MS.expected(thin, "Gamma", "Delta") is None  # below MIN_MATCHES


def test_over_under_is_a_monotonic_poisson_tail():
    ou = MS.over_under(10.0, (8.5, 9.5, 10.5, 11.5))
    assert list(ou) == [8.5, 9.5, 10.5, 11.5]
    assert ou[8.5] > ou[9.5] > ou[10.5] > ou[11.5]
    assert math.isclose(MS.over_probability(10.0, 9.5), 1 - MS._poisson_cdf(9, 10.0))
    assert math.isclose(MS.over_probability(2.0, 0.5), 1 - math.exp(-2.0))  # P(>0) = 1 - P(0)


def test_no_matches_raises():
    import pytest
    with pytest.raises(ValueError):
        MS.fit_rates([])


# ------------------------------------------------------------------ service plumbing
def finished(home, away, hc, ac, hy, ay, hr, ar, days_ago, source="football-data.co.uk", ext=None):
    kickoff = NOW - timedelta(days=days_ago)
    return FixtureData(source, ext or f"{home}{away}{days_ago}", "PL", "Premier League", home, away, kickoff,
                       "FINISHED", 2, 1, NOW, home_corners=hc, away_corners=ac, home_yellows=hy, away_yellows=ay,
                       home_reds=hr, away_reds=ar)


def test_stat_matches_reads_corners_and_builds_cards_from_bookings():
    with session_scope() as s:
        S.upsert_fixtures(s, [finished("Alpha", "Beta", 7, 4, 2, 3, 1, 0, k) for k in range(1, 6)])
        corners = S.stat_matches(s, "corners")
        assert len(corners) == 5 and corners[0].home_value == 7 and corners[0].away_value == 4
        cards = S.stat_matches(s, "cards")
        assert cards[0].home_value == 2 + 2 * 1 and cards[0].away_value == 3 + 2 * 0  # yellow=1, red=2


def test_a_source_without_stats_never_erases_them_and_rows_are_deduplicated():
    with session_scope() as s:
        rich = finished("Alpha", "Beta", 9, 5, 1, 1, 0, 0, 3, ext="m1")
        S.upsert_fixtures(s, [rich])
        bare = FixtureData("football-data.org", "77", "PL", "Premier League", "Alpha", "Beta",
                           NOW - timedelta(days=3), "FINISHED", 2, 1, NOW)
        S.upsert_fixtures(s, [bare, dataclasses.replace(rich, home_corners=None, away_corners=None)])
        stored = s.query(D.Fixture).filter_by(source="football-data.co.uk").one()
        assert stored.home_corners == 9  # a later None did not wipe it
        assert len(S.stat_matches(s, "corners")) == 1  # the two sources are one real match


def test_predict_match_stats_gives_form_total_and_over_under():
    with session_scope() as s:
        history = ([finished("Alpha", "Zeta", 9, 3, 1, 2, 0, 0, k) for k in range(2, 30)]
                   + [finished("Zeta", "Beta", 4, 4, 2, 2, 0, 0, k) for k in range(2, 30)])
        S.upsert_fixtures(s, history)
        S.upsert_fixtures(s, [FixtureData("test", "up1", "PL", "Premier League", "Alpha", "Zeta",
                                          NOW + timedelta(days=1), "TIMED", None, None, NOW)])
        fx = s.query(D.Fixture).filter_by(external_id="up1").one()
        pred = S.predict_match_stats(s, fx, "corners")
        assert pred["home_form"].produced > pred["away_form"].produced  # Alpha wins more corners
        assert pred["expected_total"] > 0 and set(pred["over_under"]) == set(MS.CORNER_LINES)
        assert S.predict_match_stats(s, fx, "cards") is not None
        lonely = FixtureData("test", "up2", "PL", "Premier League", "Newbie", "Stranger",
                             NOW + timedelta(days=1), "TIMED", None, None, NOW)
        S.upsert_fixtures(s, [lonely])
        assert S.predict_match_stats(s, s.query(D.Fixture).filter_by(external_id="up2").one(), "corners") is None


# ------------------------------------------------------------------ command
async def test_corners_command_shows_both_statistics(monkeypatch):
    from football_hunter import intel_commands
    from tests.test_intel_commands import full_bot, interaction

    with session_scope() as s:
        S.upsert_fixtures(s, [finished("Alpha", "Zeta", 8, 4, 2, 2, 0, 0, k) for k in range(2, 30)]
                          + [finished("Zeta", "Alpha", 5, 6, 1, 3, 0, 1, k) for k in range(2, 30)]
                          + [FixtureData("test", "upc", "PL", "Premier League", "Alpha", "Zeta",
                                         NOW + timedelta(days=1), "TIMED", None, None, NOW)])
        fid = s.query(D.Fixture).filter_by(external_id="upc").one().id
    monkeypatch.setattr(intel_commands, "datetime", datetime)
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["corners"](i, fid)
    embed = i.followup.send.await_args.kwargs["embed"]
    text = " ".join(f.name + f.value for f in embed.fields)
    assert "الركنيات" in text and "الكروت" in text and "الإجمالي" in text and "فوق 9.5" in text
    i = interaction()
    await bot.tree.commands["corners"](i, 999999)
    assert "لم أجد" in i.followup.send.await_args.args[0]


def test_stat_line_picks_the_most_informative_over_under():
    pred = {"expected_total": 10.2, "league_average": 10.0,
            "over_under": {8.5: 0.78, 9.5: 0.64, 10.5: 0.49, 11.5: 0.33}}
    from football_hunter.intel_commands import stat_line
    line = stat_line(pred, "ركنيات")
    assert "~10.2" in line and "أكثر من 10.5: 49%" in line  # 0.49 is closest to a coin flip


def test_stat_matches_merges_complementary_values_from_sources():
    with session_scope() as s:
        first = finished("Alpha", "Beta", 9, None, 1, 1, 0, 0, 3, ext="merge-a")
        second = dataclasses.replace(
            finished("Alpha", "Beta", None, 5, 1, 1, 0, 0, 3, ext="merge-b"),
            source="other-source",
        )
        S.upsert_fixtures(s, [first, second])
        rows = S.stat_matches(s, "corners")
        assert len(rows) == 1
        assert (rows[0].home_value, rows[0].away_value) == (9.0, 5.0)


def test_conflicting_final_scores_are_excluded_from_training():
    with session_scope() as s:
        first = finished("Alpha", "Beta", 9, 5, 1, 1, 0, 0, 3, ext="score-a")
        second = dataclasses.replace(
            first, source="other-source", external_id="score-b", home_goals=3,
        )
        S.upsert_fixtures(s, [first, second])
        assert S.finished_matches(s) == []
        assert S.finished_results(s) == []


def test_conflicting_stat_values_are_excluded_for_that_stat():
    with session_scope() as s:
        first = finished("Alpha", "Beta", 9, 5, 1, 1, 0, 0, 3, ext="corners-a")
        second = dataclasses.replace(
            first, source="other-source", external_id="corners-b", home_corners=10,
        )
        S.upsert_fixtures(s, [first, second])
        assert S.stat_matches(s, "corners") == []


def test_same_teams_and_date_in_different_leagues_are_not_merged():
    with session_scope() as s:
        first = finished("Alpha", "Beta", 9, 5, 1, 1, 0, 0, 3, ext="league-a")
        second = dataclasses.replace(
            first, source="other-source", external_id="league-b",
            league_code="CUP", league_name="Cup",
        )
        S.upsert_fixtures(s, [first, second])
        assert len(S.finished_matches(s)) == 2
